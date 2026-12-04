"""Verify that EPUB repairs affect only supported covers, headings, and promotions."""

import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZIP_STORED, ZipFile

from periodical_feed.epub import OPF_NS, XHTML_NS, RepairResult, repair_epub

CONTAINER = """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="EPUB/package.opf"/></rootfiles>
</container>"""
PACKAGE = """<package xmlns="http://www.idpf.org/2007/opf" version="{version}">
  <manifest>
    <item id="nav" href="navigation/nav.xhtml" properties="nav"/>
    <item id="toc" href="book_toc.html"/>
    <item id="section" href="sections/Section%20one.xhtml"/>
    <item id="article" href="sections/article.xhtml"/>
  </manifest>
  <spine><itemref idref="section"/><itemref idref="article"/></spine>
</package>"""
NAVIGATION = """<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
  <body><nav epub:type="toc"><ol>
    <li><span class="section"><em>News</em></span>
      <ol><li><a href="../sections/article.xhtml">Article</a></li></ol></li>
    <li><span>Unmatched</span>
      <ol><li><a href="../sections/article.xhtml">Another article</a></li></ol></li>
  </ol></nav></body>
</html>"""
ARTICLE = '<html xmlns="http://www.w3.org/1999/xhtml"><body><h1 id="start">News</h1></body></html>'
PROMOTION = b'<html xmlns="http://www.w3.org/1999/xhtml"><body>Example promotion</body></html>'
COVER_IMAGE = b"Illustrated cover image"


class EPUBRepairTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "source.epub"
        self.destination = Path(directory.name) / "fixed.epub"

    def make_book(
        self,
        *,
        version: str = "3.0",
        extra_section_link: str = "",
        promotion: bytes | None = None,
        link_to_promotion: bool = False,
        promotion_media_type: str = "application/xhtml+xml",
        cover_linear: str | None = None,
        cover_matches: bool = True,
    ) -> None:
        toc = f"""<html xmlns="{XHTML_NS}"><body>
          <a class="sec_toc_item" href="sections/Section%20one.xhtml#start">News</a>
          {extra_section_link}
          <a href="sections/article.xhtml">Unmatched</a>
        </body></html>"""
        package = PACKAGE.format(version=version)
        article = ARTICLE
        if cover_linear is not None:
            if version.startswith("3."):
                cover_property = ' properties="cover-image"'
                cover_markup = '<img src="images/cover.jpg" alt="Cover"/>'
            else:
                cover_property = ""
                metadata = '<metadata><meta name="cover" content="cover-image"/></metadata>'
                package = package.replace("<manifest>", f"{metadata}<manifest>")
                cover_markup = (
                    '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
                    '<image xlink:href="images/cover.jpg"/></svg>'
                )
            if not cover_matches:
                cover_markup = '<p>Supplementary notes</p>'
            cover_page = f'<html xmlns="{XHTML_NS}"><body>{cover_markup}</body></html>'
            cover_items = (
                '<item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>'
                f'<item id="cover-image" href="images/cover.jpg" media-type="image/jpeg"{cover_property}/>'
            )
            linear = f' linear="{cover_linear}"' if cover_linear else ""
            package = package.replace("</manifest>", f"{cover_items}</manifest>")
            package = package.replace("<spine>", f'<spine><itemref idref="cover"{linear}/>')
        if promotion is not None:
            package = package.replace(
                "</manifest>",
                f'<item id="promo" href="promotion.xhtml" media-type="{promotion_media_type}"/></manifest>',
            ).replace("</spine>", '<itemref idref="promo"/></spine>')
            if link_to_promotion:
                article = article.replace("</body>", '<a href="../promotion%2Exhtml">See more</a></body>')
        with ZipFile(self.source, "w") as book:
            book.writestr("mimetype", b"application/epub+zip", ZIP_STORED)
            book.writestr("META-INF/container.xml", CONTAINER)
            book.writestr("EPUB/package.opf", package)
            book.writestr("EPUB/navigation/nav.xhtml", NAVIGATION)
            book.writestr("EPUB/book_toc.html", toc)
            book.writestr("EPUB/sections/Section one.xhtml", ARTICLE)
            book.writestr("EPUB/sections/article.xhtml", article)
            if cover_linear is not None:
                book.writestr("EPUB/cover.xhtml", cover_page)
                book.writestr("EPUB/images/cover.jpg", COVER_IMAGE)
            if promotion is not None:
                book.writestr("EPUB/promotion.xhtml", promotion)

    def test_links_only_verified_headings_and_preserves_the_package(self) -> None:
        self.make_book()
        original_bytes = self.source.read_bytes()
        self.assertEqual(repair_epub(self.source, self.destination), RepairResult(linked_headings=1))
        self.assertEqual(self.source.read_bytes(), original_bytes)

        with ZipFile(self.source) as original, ZipFile(self.destination) as repaired:
            self.assertEqual(original.namelist(), repaired.namelist())
            self.assertEqual(repaired.infolist()[0].filename, "mimetype")
            self.assertEqual(repaired.infolist()[0].compress_type, ZIP_STORED)
            self.assertIsNone(repaired.testzip())
            nav_path = "EPUB/navigation/nav.xhtml"
            for name in original.namelist():
                if name != nav_path:
                    self.assertEqual(original.read(name), repaired.read(name))
            nav_bytes = repaired.read(nav_path)
            self.assertIn(b"<!DOCTYPE html>", nav_bytes)
            nav = ET.fromstring(nav_bytes)
            root_list = nav.find(f".//{{{XHTML_NS}}}nav/{{{XHTML_NS}}}ol")
            first, second = root_list
            self.assertEqual(first[0].get("href"), "../sections/Section%20one.xhtml#start")
            self.assertEqual(first[0].get("class"), "section")
            self.assertEqual(first[0][0].text, "News")
            self.assertEqual(first[1][0][0].get("href"), "../sections/article.xhtml")
            self.assertEqual(second[0].tag, f"{{{XHTML_NS}}}span")

    def test_does_not_write_a_copy_for_epub2_or_ambiguous_headings(self) -> None:
        self.make_book(version="2.0")
        self.assertEqual(repair_epub(self.source, self.destination), RepairResult())
        self.make_book(extra_section_link='<a class="sec_toc_item" href="sections/article.xhtml">News</a>')
        self.assertEqual(repair_epub(self.source, self.destination), RepairResult())
        self.assertFalse(self.destination.exists())

    def test_restores_only_the_verified_cover_to_the_reading_order(self) -> None:
        for version, headings in (("2.0", 0), ("3.0", 1)):
            with self.subTest(version=version):
                self.make_book(version=version, cover_linear="no")
                self.assertEqual(
                    repair_epub(self.source, self.destination),
                    RepairResult(linked_headings=headings, cover_made_linear=True),
                )
                with ZipFile(self.source) as original, ZipFile(self.destination) as updated:
                    self.assertEqual(updated.read("EPUB/cover.xhtml"), original.read("EPUB/cover.xhtml"))
                    self.assertEqual(updated.read("EPUB/images/cover.jpg"), COVER_IMAGE)
                    package = ET.fromstring(updated.read("EPUB/package.opf"))
                    refs = package.findall(f"{OPF_NS}spine/{OPF_NS}itemref")
                    self.assertEqual([ref.get("idref") for ref in refs], ["cover", "section", "article"])
                    self.assertIsNone(refs[0].get("linear"))
                self.assertEqual(repair_epub(self.destination, self.source), RepairResult())
                self.destination.unlink()

    def test_keeps_already_linear_covers_and_unverified_pages_as_they_are(self) -> None:
        for linear, matches in (("", True), ("yes", True), ("no", False)):
            with self.subTest(linear=linear, matches=matches):
                self.make_book(version="2.0", cover_linear=linear, cover_matches=matches)
                self.assertEqual(repair_epub(self.source, self.destination), RepairResult())
                self.assertFalse(self.destination.exists())

    def test_refuses_to_overwrite_an_existing_output(self) -> None:
        self.make_book()
        self.destination.write_bytes(b"existing file")
        with self.assertRaises(FileExistsError):
            repair_epub(self.source, self.destination)
        self.assertEqual(self.destination.read_bytes(), b"existing file")

    def test_removes_only_the_recognized_promo_page_and_its_package_entries(self) -> None:
        self.make_book(promotion=PROMOTION, promotion_media_type="text/html", cover_linear="no")
        fingerprints = {len(PROMOTION): hashlib.sha256(PROMOTION).hexdigest()}
        with patch.dict("periodical_feed.epub._PROMOTIONAL_PAGE_DIGESTS", fingerprints):
            result = repair_epub(self.source, self.destination)
        self.assertEqual(result, RepairResult(linked_headings=1, removed_pages=1, cover_made_linear=True))
        with ZipFile(self.destination) as updated:
            self.assertIsNone(updated.testzip())
            self.assertNotIn("EPUB/promotion.xhtml", updated.namelist())
            self.assertEqual(updated.read("EPUB/sections/article.xhtml"), ARTICLE.encode())
            package = ET.fromstring(updated.read("EPUB/package.opf"))
            self.assertNotIn("promo", [item.get("id") for item in package.findall(f".//{OPF_NS}item")])
            refs = package.findall(f"{OPF_NS}spine/{OPF_NS}itemref")
            self.assertNotIn("promo", [ref.get("idref") for ref in refs])
            self.assertEqual(refs[0].attrib, {"idref": "cover"})

    def test_keeps_a_linked_promotion_or_a_different_document_with_the_same_size(self) -> None:
        fingerprints = {len(PROMOTION): hashlib.sha256(PROMOTION).hexdigest()}
        samples = [(PROMOTION, True), (PROMOTION.replace(b"Example", b"Article"), False)]
        with patch.dict("periodical_feed.epub._PROMOTIONAL_PAGE_DIGESTS", fingerprints):
            for promotion, linked in samples:
                with self.subTest(linked=linked):
                    self.make_book(promotion=promotion, link_to_promotion=linked)
                    self.assertEqual(
                        repair_epub(self.source, self.destination), RepairResult(linked_headings=1)
                    )
                    with ZipFile(self.destination) as updated:
                        self.assertEqual(updated.read("EPUB/promotion.xhtml"), promotion)
                    self.destination.unlink()
