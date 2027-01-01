#!/usr/bin/env python3
"""Validate and sort data/datasets.json, then generate README.md from it.

  python scripts/build.py                      validate, sort the data and write README.md
  python scripts/build.py --check              fail if the data or README.md are out of date
  python scripts/build.py --links              also check that every link works
  python scripts/build.py --links --base FILE  only check links that are not in FILE, an older datasets.json
"""

import argparse
import json
import re
import socket
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from multiprocessing.pool import ThreadPool
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = "https://nbharathik.github.io/awesome-bim-datasets/"
FIELDS = ("name", "category", "description", "license", "access", "year", "added", "url", "data", "paper", "code")
REQUIRED = ("name", "category", "description", "license", "url")
LINKS = ("url", "data", "paper", "code")
ACCESS = {"account": "free account", "request": "on request"}


def load():
    data = json.loads((ROOT / "data/datasets.json").read_text(encoding="utf-8"))
    categories = {c["id"] for c in data["categories"]}
    errors, names, urls = [], set(), set()
    for d in data["datasets"]:
        name = d.get("name", "?")
        wrong = [k for k in FIELDS if k != "year" and not isinstance(d.get(k, ""), str)]
        if wrong:
            errors.append(f"{name}: {', '.join(wrong)} must be text in quotes. Leave out what you do not know")
            continue
        d.setdefault("added", time.strftime("%Y-%m"))
        errors += [f"{name}: missing {k}" for k in REQUIRED if not str(d.get(k, "")).strip()]
        errors += [f"{name}: unknown field {k}" for k in d if k not in FIELDS]
        errors += [f"{name}: {k} must be one link that starts with http:// or https://, without spaces"
                   for k in LINKS if k in d and not re.fullmatch(r"https?://[^\s|]+", d[k])]
        if d.get("category") not in categories:
            errors.append(f"{name}: unknown category {d.get('category')}")
        if name.casefold() in names:
            errors.append(f"{name}: duplicate name")
        if d.get("url") in urls:
            errors.append(f"{name}: {d.get('url')} is already listed")
        links = [d[k] for k in LINKS if k in d]
        if len(links) > len(set(links)):
            errors.append(f"{name}: the same link is used twice")
        if d.get("access", "account") not in ACCESS:
            errors.append(f"{name}: access must be account or request, or left out for a direct download")
        if d.get("year", 2000) not in range(1900, 2100):
            errors.append(f"{name}: year must be a number such as 2026, without quotes")
        if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", str(d["added"])):
            errors.append(f"{name}: added must be a month such as 2026-01")
        if d.get("description", "").endswith("."):
            errors.append(f"{name}: remove the period at the end of the description")
        names.add(name.casefold())
        urls.add(d.get("url"))
    errors += [f"Related list {r.get('name', '?')}: needs name, url and note" for r in data["related"] if set(r) != {"name", "url", "note"}]
    if "\\u2014" in json.dumps(data):
        errors.append("Use a comma or colon instead of an em dash")
    if errors:
        sys.exit("\n".join(errors))
    order = [c["id"] for c in data["categories"]]
    data["datasets"] = sorted(({k: d[k] for k in FIELDS if k in d} for d in data["datasets"]),
                              key=lambda d: (order.index(d["category"]), unicodedata.normalize("NFKD", d["name"]).casefold()))
    return data


def dump(data):
    rows = lambda items: ",\n".join("    " + json.dumps(item, ensure_ascii=False) for item in items)
    return "{\n" + ",\n".join(f'  "{k}": [\n{rows(data[k])}\n  ]' for k in ("categories", "related", "datasets")) + "\n}\n"


def anchor(title):
    return re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", title.lower()))


def cell(text):
    return str(text).replace("|", "\\|")


def readme(data):
    datasets = data["datasets"]
    lines = [
        "# Awesome BIM Datasets [![Awesome](https://awesome.re/badge.svg)](https://awesome.re)",
        "",
        "> A curated list of open datasets for Building Information Modeling (BIM) and the built environment.",
        "",
        f"**[Search all {len(datasets)} datasets on the website]({SITE})** · [Recently added]({SITE}?sort=added) · "
        "[Suggest a dataset](https://github.com/nbharathik/awesome-bim-datasets/issues/new?template=add-dataset.yml)",
        "",
        "## Contents",
        "",
    ]
    groups = [(c, [d for d in datasets if d["category"] == c["id"]]) for c in data["categories"]]
    lines += [f"- [{c['name']}](#{anchor(c['name'])}) ({len(items)})" for c, items in groups if items]
    lines += ["- [Related lists](#related-lists)", ""]
    for c, items in groups:
        if not items:
            continue
        lines += [f"## {c['name']}", "", "| Dataset | Description | Year | License | Links |", "| --- | --- | --- | --- | --- |"]
        for d in items:
            license = d["license"] + (f", {ACCESS[d['access']]}" if "access" in d else "")
            links = " · ".join(f"[{k.title()}]({d[k]})" for k in ("data", "paper", "code") if k in d)
            lines.append(f"| [{cell(d['name'])}]({d['url']}) | {cell(d['description'])} | {d.get('year', '')} | {cell(license)} | {links} |")
        lines.append("")
    lines += ["## Related lists", ""]
    lines += [f"- [{r['name']}]({r['url']}): {r['note']}." for r in data["related"]]
    lines += [
        "",
        "## Contributing",
        "",
        "All entries live in [`data/datasets.json`](data/datasets.json). This README is generated from it and the website"
        " reads it directly. See [CONTRIBUTING.md](CONTRIBUTING.md).",
        "",
        "Licenses are shown as stated by each provider. Check the source before use. This list is released under [CC0](LICENSE).",
        "",
    ]
    return "\n".join(lines)


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (link check; awesome-bim-datasets)"})
    with urllib.request.urlopen(request, timeout=30) as response:
        path = lambda u: urllib.parse.urlsplit(u).path.strip("/")
        return "unclear: redirects to the home page" if path(url) and not path(response.url) else "ok"


def status(url, pauses=(5, 20, 0)):
    """Return "ok", or "broken", "blocked" or "unclear" with the reason."""
    doi = re.match(r"https?://doi\.org/(10\..+)", url)
    if doi:  # ask the DOI registry, because many publishers block or limit automated requests
        url = "https://doi.org/api/handles/" + urllib.parse.quote(urllib.parse.unquote(doi[1]))
    for pause in pauses:
        try:
            return fetch(url)
        except urllib.error.HTTPError as error:
            if error.code in (403, 405, 406):
                return f"blocked: {error.code}"
            if 400 <= error.code < 500 and error.code != 429:
                return f"broken: {error.code}"
            result = f"unclear: {error.code}"
        except Exception as error:
            reason = getattr(error, "reason", error)
            result = f"{'broken' if isinstance(reason, socket.gaierror) else 'unclear'}: {reason}"
        time.sleep(pause)
    return result


def check_site(urls, limit=600):
    """Check the links of one site one by one, so that it is not flooded. Skip the rest after ten minutes."""
    start, results = time.monotonic(), []
    for url in urls:
        late = time.monotonic() - start > limit
        results.append(("unclear: skipped, the site is slow or not answering" if late else status(url), url))
    return results


def check_links(data, base=None):
    collect = lambda data: {d[k]: d["name"] for d in data["related"] + data["datasets"] for k in LINKS if k in d}
    old = collect(base) if base else {}
    links = {url: name for url, name in collect(data).items() if url not in old}
    hosts = defaultdict(list)
    for url in links:
        hosts[urllib.parse.urlsplit(url).netloc].append(url)
    with ThreadPool(16) as pool:
        results = [result for part in pool.map(check_site, hosts.values(), 1) for result in part]
    for result, url in sorted(results):
        if result != "ok":
            print(f"{result}  {links[url]}  {url}")
    count = lambda kind: sum(result.startswith(kind) for result, _ in results)
    print(f"Checked {len(results)} links: {count('broken')} broken, {count('unclear')} without a clear answer, "
          f"{count('blocked')} closed to automated checks.")
    return count("broken")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail if the data or README.md are out of date")
    parser.add_argument("--links", action="store_true", help="check that every link works")
    parser.add_argument("--base", type=Path, help="with --links: skip links that are already in this older datasets.json")
    args = parser.parse_args()
    data = load()
    for name, text in {"data/datasets.json": dump(data), "README.md": readme(data)}.items():
        path = ROOT / name
        if not args.check:
            path.write_bytes(text.encode("utf-8"))
        elif path.read_text(encoding="utf-8") != text:
            sys.exit(f"{name} is out of date. Run: python scripts/build.py")
    print(f"{len(data['datasets'])} datasets OK.")
    if args.links and check_links(data, json.loads(args.base.read_text(encoding="utf-8")) if args.base else None):
        sys.exit(1)


if __name__ == "__main__":
    main()
