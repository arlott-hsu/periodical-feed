# Periodical Feed

Follow recent issues of **The Economist**, **The New Yorker**, **The Atlantic**, and **Wired** in one RSS feed.

**[Subscribe to the RSS feed](https://arlott-hsu.github.io/periodical-feed/feed.xml)**

Copy the feed URL into your RSS reader. Open an issue's link to download its EPUB and read it in your preferred EPUB reader.

The feed lists the latest eight available issues per publication and checks for updates daily at 04:00 China Standard Time (UTC+8). Issues from the upstream archive are mirrored as GitHub Release attachments. The mirror restores verified cover pages to the reading order, adds links to grouped EPUB 3 navigation headings, and removes recognized reader-app promotion pages. [Upstream source](https://github.com/hehonghui/awesome-english-ebooks)

<details>
<summary>Build and host your own feed</summary>

### Build locally

The generator uses the Python 3.12 standard library. Set the feed title, enabled publications, and number of issues per publication in the configuration file. [config.toml](config.toml)

Run the following commands from the project root.

```sh
python3 -m unittest discover -s tests -v
python3 -m periodical_feed
```

The local build writes `site/feed.xml` with upstream download links. Use `--config` and `--output` to select a different configuration or output path.

To repair an EPUB locally, run `python3 -m periodical_feed.epub issue.epub`. A repair produces `issue.fixed.epub` alongside the original.

Each RSS 2.0 item includes an EPUB URL in both `link` and `enclosure`. Its `guid` is based on the publication ID and issue date, so it stays stable when the source file moves or is renamed.

### Publish on GitHub Pages

1. Push the project to your default branch.
2. Under **Settings → Pages → Build and deployment → Source**, select **GitHub Actions**. GitHub Free requires a public repository for Pages. [GitHub Pages setup](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)
3. Open **Actions → Publish periodical feed → Run workflow** and run it on your default branch.
4. Append `feed.xml` to the deployment's site URL to get your subscription URL.

The workflow mirrors the issues in the current RSS window into yearly Releases. Each issue uses a fixed filename such as `economist-1843-09-02.epub`. When the file changes, the workflow deletes the old attachment and uploads its replacement under the same name. Release notes record source fingerprints and asset IDs so unchanged files can be reused. The workflow publishes the feed after all current assets are available.

</details>
