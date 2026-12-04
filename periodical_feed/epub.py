"""Repair EPUB covers and navigation, and remove known promotional pages."""

import argparse
import hashlib
import os
import posixpath
from collections import defaultdict
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, unquote_to_bytes, urlsplit
from xml.dom import Node, minidom
from xml.etree import ElementTree as ET
from xml.parsers.expat import ExpatError
from zipfile import ZIP_STORED, BadZipFile, ZipFile

XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
OPF_NAMESPACE = "http://www.idpf.org/2007/opf"
OPF_NS = f"{{{OPF_NAMESPACE}}}"
CONTAINER_NS = "{urn:oasis:names:tc:opendocument:xmlns:container}"
# The same reader-app promotion has two serialized forms in the upstream editions.
_PROMOTIONAL_PAGE_DIGESTS = {
    1435: "47bffa0c6291fda07a4f50a933d250922777334b71dffdc810e79770b00fb4f4",
    1407: "5c1e73a0a74226ccc68477501bdb538145d2d39c9519bc836a0794cf325a4702",
}
_LINKED_DOCUMENT_EXTENSIONS = (".html", ".xhtml", ".ncx", ".opf", ".svg", ".xml", ".smil", ".css", ".js")


@dataclass(frozen=True)
class RepairResult:
    linked_headings: int = 0
    removed_pages: int = 0
    cover_made_linear: bool = False

    def __bool__(self) -> bool:
        return bool(self.linked_headings or self.removed_pages or self.cover_made_linear)


def _resolve(source: str, href: str) -> tuple[str, str] | None:
    url = urlsplit(href)
    path = unquote(url.path)
    if url.scheme or url.netloc or url.query or path.startswith("/"):
        return None
    target = posixpath.normpath(posixpath.join(posixpath.dirname(source), path)) if path else source
    if target == ".." or target.startswith("../"):
        return None
    return target, unquote(url.fragment)


def _label(text: str) -> str:
    return " ".join(text.split()).casefold()


def _dom_text(node: Node) -> str:
    if node.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE):
        return node.data
    return "".join(_dom_text(child) for child in node.childNodes)


def _section_links(
    archive: ZipFile, toc_path: str, spine_paths: set[str]
) -> dict[str, set[tuple[str, str]]]:
    links: dict[str, set[tuple[str, str]]] = defaultdict(set)
    anchors: dict[str, set[str]] = {}
    toc = ET.fromstring(archive.read(toc_path))
    for section in toc.iter(f"{{{XHTML_NS}}}a"):
        if "sec_toc_item" not in section.get("class", "").split():
            continue
        target = _resolve(toc_path, section.get("href", ""))
        if target is None or target[0] not in spine_paths:
            continue
        path, fragment = target
        if fragment:
            if path not in anchors:
                document = ET.fromstring(archive.read(path))
                anchors[path] = {
                    anchor
                    for node in document.iter()
                    for anchor in (node.get("id"), node.get("name"))
                    if anchor
                }
            if fragment not in anchors[path]:
                continue
        links[_label("".join(section.itertext()))].add(target)
    return links


def _package(archive: ZipFile) -> tuple[str, ET.Element]:
    if archive.read("mimetype") != b"application/epub+zip":
        raise ValueError("The archive does not declare the EPUB media type.")
    container = ET.fromstring(archive.read("META-INF/container.xml"))
    rootfile = container.find(f".//{CONTAINER_NS}rootfile")
    if rootfile is None or not rootfile.get("full-path"):
        raise ValueError("The EPUB container does not identify its package document.")
    package_path = rootfile.attrib["full-path"]
    return package_path, ET.fromstring(archive.read(package_path))


def _nonlinear_cover(archive: ZipFile, package_path: str, package: ET.Element) -> str | None:
    first_page = package.find(f"{OPF_NS}spine/{OPF_NS}itemref")
    if first_page is None or first_page.get("linear") != "no":
        return None

    first_id = first_page.get("idref")
    cover_ids = {
        meta.get("content")
        for meta in package.findall(f"{OPF_NS}metadata/{OPF_NS}meta")
        if meta.get("name") == "cover" and meta.get("content")
    }
    cover_paths = set()
    page_path = None
    archive_paths = set(archive.namelist())
    for item in package.findall(f"{OPF_NS}manifest/{OPF_NS}item"):
        target = _resolve(package_path, item.get("href", ""))
        if target is None or target[0] not in archive_paths:
            continue
        path, _ = target
        media_type = item.get("media-type", "")
        if item.get("id") == first_id and media_type == "application/xhtml+xml":
            page_path = path
        if media_type.startswith("image/") and (
            item.get("id") in cover_ids or "cover-image" in item.get("properties", "").split()
        ):
            cover_paths.add(path)
    if page_path is None or not cover_paths:
        return None

    # Match the declared cover image to an image used on the first page.
    try:
        page = ET.fromstring(archive.read(page_path))
    except ET.ParseError:
        return None
    images = [image.get("src") for image in page.iter(f"{{{XHTML_NS}}}img")]
    images.extend(
        image.get("href") or image.get(f"{{{XLINK_NS}}}href")
        for image in page.iter(f"{{{SVG_NS}}}image")
    )
    for href in images:
        if href and (target := _resolve(page_path, href)) is not None and target[0] in cover_paths:
            return first_id
    return None


def _navigation_patch(
    archive: ZipFile, package_path: str, package: ET.Element
) -> tuple[str, bytes, int] | None:
    if not package.get("version", "").startswith("3."):
        return None

    manifest = package.findall(f"{OPF_NS}manifest/{OPF_NS}item")
    paths = {}
    nav_paths = []
    toc_paths = []
    for item in manifest:
        target = _resolve(package_path, item.get("href", ""))
        if target is None:
            continue
        path, _ = target
        paths[item.get("id")] = path
        if "nav" in item.get("properties", "").split():
            nav_paths.append(path)
        if posixpath.basename(path) in ("book_toc.html", "book_toc.xhtml"):
            toc_paths.append(path)
    if len(nav_paths) != 1 or len(toc_paths) != 1:
        return None

    nav_path = nav_paths[0]
    with minidom.parseString(archive.read(nav_path)) as nav:
        toc = next(
            (
                node
                for node in nav.getElementsByTagNameNS(XHTML_NS, "nav")
                if "toc" in node.getAttributeNS(EPUB_NS, "type").split()
            ),
            None,
        )
        if toc is None:
            return None
        headings = []
        for item in toc.getElementsByTagNameNS(XHTML_NS, "li"):
            children = {
                child.localName: child
                for child in item.childNodes
                if child.nodeType == Node.ELEMENT_NODE and child.namespaceURI == XHTML_NS
            }
            if "span" in children and "ol" in children and "a" not in children:
                headings.append(children["span"])
        if not headings:
            return None

        spine_paths = {
            paths[item.get("idref")]
            for item in package.findall(f"{OPF_NS}spine/{OPF_NS}itemref")
            if item.get("idref") in paths
        }
        spine_paths.intersection_update(archive.namelist())
        links = _section_links(archive, toc_paths[0], spine_paths)
        repaired = 0
        for heading in headings:
            targets = links.get(_label(_dom_text(heading)), set())
            if len(targets) != 1:
                continue
            target, fragment = next(iter(targets))
            href = quote(posixpath.relpath(target, posixpath.dirname(nav_path) or "."))
            if fragment:
                href += "#" + quote(fragment, safe="")
            name = f"{heading.prefix}:a" if heading.prefix else "a"
            link = nav.createElementNS(XHTML_NS, name)
            for attribute, value in heading.attributes.items():
                link.setAttribute(attribute, value)
            link.setAttribute("href", href)
            while heading.firstChild is not None:
                link.appendChild(heading.firstChild)
            heading.parentNode.replaceChild(link, heading)
            repaired += 1
        return (nav_path, nav.toxml(encoding="utf-8"), repaired) if repaired else None


def _has_incoming_link(archive: ZipFile, package_path: str, ad_path: str) -> bool:
    basename = posixpath.basename(ad_path).encode()
    return any(
        basename in unquote_to_bytes(archive.read(path))
        for path in archive.namelist()
        if path not in (package_path, ad_path) and path.lower().endswith(_LINKED_DOCUMENT_EXTENSIONS)
    )


def _unlinked_promotions(archive: ZipFile, package_path: str, package: ET.Element) -> dict[str, str]:
    manifest = package.find(f"{OPF_NS}manifest")
    spine = package.find(f"{OPF_NS}spine")
    if manifest is None or spine is None:
        return {}

    names = set(archive.namelist())
    removed = {}
    remaining = len(spine)
    for item in manifest.findall(f"{OPF_NS}item"):
        item_id = item.get("id")
        if not item_id or item.get("media-type") not in ("application/xhtml+xml", "text/html"):
            continue
        refs = [ref for ref in spine.findall(f"{OPF_NS}itemref") if ref.get("idref") == item_id]
        target = _resolve(package_path, item.get("href", ""))
        if not refs or len(refs) >= remaining or target is None or target[0] not in names:
            continue

        ad_path = target[0]
        digest = _PROMOTIONAL_PAGE_DIGESTS.get(archive.getinfo(ad_path).file_size)
        if digest is None or hashlib.sha256(archive.read(ad_path)).hexdigest() != digest:
            continue
        if any(
            node.get(key) in (item_id, f"#{item_id}")
            for node in package.iter()
            if node not in refs
            for key in ("idref", "refines", "fallback", "media-overlay", "toc", "page-map")
        ):
            continue
        if any(
            (reference := _resolve(package_path, node.get("href", ""))) is not None
            and reference[0] == ad_path
            for node in package.iter()
            if node is not item and "href" in node.attrib
        ):
            continue
        if _has_incoming_link(archive, package_path, ad_path):
            continue

        removed[item_id] = ad_path
        remaining -= len(refs)
    return removed


def _serialize_package(source: bytes, removed: dict[str, str], cover_id: str | None) -> bytes:
    # Preserve declarations and namespaces in the original package document.
    with minidom.parseString(source) as document:
        for item in list(document.getElementsByTagNameNS(OPF_NAMESPACE, "item")):
            if item.getAttribute("id") in removed:
                item.parentNode.removeChild(item)
        for ref in list(document.getElementsByTagNameNS(OPF_NAMESPACE, "itemref")):
            item_id = ref.getAttribute("idref")
            if item_id in removed:
                ref.parentNode.removeChild(ref)
            elif item_id == cover_id and ref.getAttribute("linear") == "no":
                ref.removeAttribute("linear")
        return document.toxml(encoding="utf-8")


def repair_epub(source: Path, destination: Path) -> RepairResult:
    """Write a repaired copy when the EPUB contains supported changes."""
    try:
        with ZipFile(source) as original:
            package_path, package = _package(original)
            patch = _navigation_patch(original, package_path, package)
            cover_id = _nonlinear_cover(original, package_path, package)
            removed = _unlinked_promotions(original, package_path, package)
            removed_paths = set(removed.values())
            replacements = {}
            linked_headings = 0
            if patch is not None:
                nav_path, nav_data, linked_headings = patch
                replacements[nav_path] = nav_data
            if removed or cover_id is not None:
                replacements[package_path] = _serialize_package(original.read(package_path), removed, cover_id)
            if not replacements:
                return RepairResult()

            with TemporaryDirectory(dir=destination.parent, prefix=".epub-repair-") as workdir:
                staged = Path(workdir) / "book.epub"
                with ZipFile(staged, "w") as updated:
                    updated.comment = original.comment
                    entries = sorted(original.infolist(), key=lambda info: info.filename != "mimetype")
                    for entry in entries:
                        if entry.filename in removed_paths:
                            continue
                        info = copy(entry)
                        if entry.filename == "mimetype":
                            info.compress_type = ZIP_STORED
                            info.extra = b""
                        if entry.filename in replacements:
                            updated.writestr(info, replacements[entry.filename])
                        else:
                            with original.open(entry) as reader, updated.open(info, "w") as writer:
                                copyfileobj(reader, writer)
                # Publish the completed file without overwriting an existing copy.
                os.link(staged, destination)
            return RepairResult(linked_headings, len(removed_paths), cover_id is not None)
    except (BadZipFile, ET.ParseError, ExpatError, KeyError) as error:
        raise ValueError(f"Invalid EPUB package: {error}") from error


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Restore EPUB covers to the reading order, repair navigation, and remove known promo pages."
    )
    parser.add_argument("source", type=Path, help="Path to the original EPUB")
    parser.add_argument("-o", "--output", type=Path, help="Path for the repaired copy")
    args = parser.parse_args()
    destination = args.output or args.source.with_name(f"{args.source.stem}.fixed.epub")
    try:
        result = repair_epub(args.source, destination)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    if result:
        print(
            f"Linked {result.linked_headings} headings and removed "
            f"{result.removed_pages} promo pages in {destination}"
        )
        if result.cover_made_linear:
            print("Restored the cover to the reading order.")
    else:
        print("No supported EPUB changes were needed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
