#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
import argparse
import hashlib
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent / "_quarto"
SECTIONS = {
    "notes": ["title", "date", "description", "image"],
    "slides": ["title", "date", "description", "venue", "image"],
}
PROJECTS = ROOT / "projects" / "projects.yml"
PROJECT_KEYS = ["title", "date", "description", "stack", "image"]
PROJECT_LINKS = ("path", "site", "source")
SKIP_DIRS = {ROOT / ".quarto", ROOT / "static" / "scenes"}
TEXT_EXTS = {
    ".md",
    ".qmd",
    ".ejs",
    ".html",
    ".yaml",
    ".yml",
    ".lua",
    ".css",
    ".scss",
    ".js",
    ".txt",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico"}
NEVER_DEAD = {
    "index.md",
    "_metadata.yaml",
    "_quarto.yaml",
    "_brand.yaml",
    "404.md",
    ".gitignore",
    ".DS_Store",
}
STUB = re.compile(r"owner to write|\bTODO\b|lorem ipsum", re.I)
LINK_PATTERNS = [
    re.compile(r"\]\(([^)\s]+)"),
    re.compile(r"<(https?://[^>\s]+)>"),
    re.compile(r"""(?:src|href|background-image)=["']([^"']+)["']"""),
]
PATH_TOKEN = re.compile(r"[\w./-]*[\w-]\.[A-Za-z0-9]{1,8}\b")
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
BOT_BLOCKED = {403, 429, 999}
PLACEHOLDER_SHA = "97dfdc370dcab40ec75fc925ab4a9db736891106ee1b1801379badd2a0f16395"
THUMB_SIZE = (640, 360)


def webp_size(p: Path) -> tuple[int, int] | None:
    head = p.read_bytes()[:30]
    if len(head) < 30 or head[:4] != b"RIFF" or head[8:12] != b"WEBP":
        return None

    def le(start: int, end: int) -> int:
        return int.from_bytes(head[start:end], "little")

    match head[12:16]:
        case b"VP8 ":
            return le(26, 28) & 0x3FFF, le(28, 30) & 0x3FFF
        case b"VP8L":
            bits = le(21, 25)
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        case b"VP8X":
            return le(24, 27) + 1, le(27, 30) + 1
    return None


failures: list[str] = []
warnings: list[str] = []


def fail(where, msg):
    failures.append(f"_quarto/{where}: {msg}")


def warn(where, msg):
    warnings.append(f"_quarto/{where}: {msg}")


def strip_code(text: str) -> str:
    return CODE.sub("", text)


def is_render_artifact(p: Path) -> bool:
    return any(part.endswith("_files") for part in p.relative_to(ROOT).parts) or (
        p.suffix == ".html" and p.with_suffix(".md").exists()
    )


def is_placeholder(p: Path) -> bool:
    return (
        p.stat().st_size == 0
        or hashlib.sha256(p.read_bytes()).hexdigest() == PLACEHOLDER_SHA
    )


def rel(p: Path) -> str:
    return os.path.relpath(p, ROOT)


def walk(include_dirs=False):
    for dirpath, dirnames, filenames in os.walk(ROOT):
        d = Path(dirpath)
        dirnames[:] = [
            n
            for n in dirnames
            if d / n not in SKIP_DIRS
            and not n.startswith(".")
            and not n.endswith("_files")
        ]
        if include_dirs:
            yield d, dirnames, filenames
        else:
            for f in filenames:
                yield d / f


def front_matter(path: Path) -> tuple[dict, str]:
    text = path.read_text()
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not m:
        return {}, text
    return yaml.safe_load(m.group(1)) or {}, m.group(2)


def resolve_local(base: Path, target: str) -> Path | None:
    target = target.split("#")[0].split("?")[0]
    if not target:
        return None
    p = (ROOT / target.lstrip("/")) if target.startswith("/") else (base / target)
    if p.is_dir():
        p = p / "index.md"
    return p.resolve()


def exists_rendered(p: Path) -> bool:
    if p.exists():
        return True
    if p.suffix == ".html":
        return p.with_suffix(".md").exists() or p.with_suffix(".qmd").exists()
    return p.name == "index.xml" and "feed:" in (p.parent / "index.md").read_text()


def check_local(where: str, base: Path, target: str):
    p = resolve_local(base, target)
    if p is None:
        return
    if not exists_rendered(p):
        fail(where, f"broken link -> {target}")
    elif p.suffix.lower() in IMAGE_EXTS and is_placeholder(p):
        fail(where, f"placeholder image -> {rel(p)}")


def classify(target: str):
    if target.startswith(("http://", "https://")):
        return "external"
    if (
        target.startswith(("mailto:", "data:", "#", "javascript:"))
        or "<%" in target
        or "{" in target
    ):
        return None
    return "local"


def check_sections():
    for section, required in SECTIONS.items():
        for d in sorted((ROOT / section).iterdir()):
            if (
                not d.is_dir()
                or d.name.startswith(("_", "."))
                or d.name.endswith("_files")
            ):
                continue
            where = f"{section}/{d.name}"
            index = d / "index.md"
            if not index.exists():
                fail(where, "directory has no index.md (dead or unfinished)")
                continue
            fm, _ = front_matter(index)
            for key in required:
                if not fm.get(key):
                    fail(where, f"missing `{key}` in front matter")
            thumb = d / "thumbnail.webp"
            if not thumb.exists():
                fail(where, "missing thumbnail.webp")
            else:
                check_thumb(where, thumb)


def check_thumb(where: str, thumb: Path):
    if is_placeholder(thumb):
        return
    size = webp_size(thumb)
    if size is None:
        fail(where, f"{thumb.name} is not a WebP")
    elif size != THUMB_SIZE:
        fail(
            where,
            f"{thumb.name} is {size[0]}x{size[1]}, expected {THUMB_SIZE[0]}x{THUMB_SIZE[1]}",
        )


def projects() -> list[dict]:
    return yaml.safe_load(PROJECTS.read_text()) or []


def check_projects():
    for i, item in enumerate(projects()):
        where = f"projects/projects.yml[{item.get('title') or i}]"
        for key in PROJECT_KEYS:
            if not item.get(key):
                fail(where, f"missing `{key}`")
        if not any(item.get(k) for k in PROJECT_LINKS):
            fail(where, "needs `path`, `site`, or `source`")
        if item.get("image"):
            thumb = resolve_local(PROJECTS.parent, item["image"])
            if thumb and thumb.exists():
                check_thumb(where, thumb)


def check_descriptions():
    cfg = yaml.safe_load((ROOT / "_quarto.yaml").read_text())
    found = [("_quarto.yaml", cfg.get("website", {}).get("description"))]
    for i, item in enumerate(projects()):
        where = f"projects/projects.yml[{item.get('title') or i}]"
        found.append((where, item.get("description")))
    for path in walk():
        if path.suffix in {".md", ".qmd"}:
            fm, _ = front_matter(path)
            found.append((rel(path), fm.get("description")))
    for where, description in found:
        if isinstance(description, str) and description.rstrip().endswith("."):
            fail(where, "`description` ends in a period")


def check_about():
    fm, body = front_matter(ROOT / "index.md")
    if not fm.get("image"):
        fail("about", "missing `image` in front matter (social card)")
    prose = re.sub(r"(?s:```.*?```)|<[^>]+>|\{[^}]*\}|^:::.*$", "", body, flags=re.M)
    bio_len = len(re.sub(r"[^\w\s]", "", STUB.sub("", prose)).split())
    if bio_len < 40:
        fail("about", f"{bio_len=} is under 40 words")


def check_config():
    cfg = yaml.safe_load((ROOT / "_quarto.yaml").read_text())
    site = cfg.get("website", {})
    if not site.get("site-url"):
        fail("config", "missing website.site-url")
    for key in ("open-graph", "twitter-card"):
        if not site.get(key):
            fail("config", f"website.{key} not enabled")
    fav = site.get("favicon")
    if not fav:
        fail("config", "missing website.favicon")
    else:
        p = ROOT / fav
        if not p.exists():
            fail("config", f"favicon missing -> {fav}")
        elif is_placeholder(p):
            fail("config", f"placeholder favicon -> {fav}")
    nav = site.get("navbar", {})
    return [
        item["href"]
        for key in ("left", "right", "tools")
        for item in nav.get(key, [])
        if "href" in item
    ]


def collect_links(nav_hrefs) -> dict[str, set[str]]:
    external: dict[str, set[str]] = {}

    def handle(where, base, target):
        kind = classify(target)
        if kind == "external":
            external.setdefault(target, set()).add(where)
        elif kind == "local":
            check_local(where, base, target)

    for href in nav_hrefs:
        handle("config navbar", ROOT, href)
    for item in projects():
        for key in (*PROJECT_LINKS, "image"):
            if isinstance(item.get(key), str):
                handle(f"projects/projects.yml[{item.get('title')}]", PROJECTS.parent, item[key])
    for path in walk():
        if path.suffix not in {".md", ".qmd"}:
            continue
        where = rel(path)
        fm, body = front_matter(path)
        body = strip_code(body)
        for key in ("link", "image", "recording_url"):
            if isinstance(fm.get(key), str):
                handle(where, path.parent, fm[key])
        if path.parent != ROOT and STUB.search(body):
            fail(where, "contains stub text")
        elif path.parent == ROOT and path.name == "index.md" and STUB.search(body):
            fail("about", "bio still contains stub text")
        for pat in LINK_PATTERNS:
            for m in pat.finditer(body):
                handle(where, path.parent, m.group(1))
    return external


def fetch_once(url: str, headers: dict) -> int | str:
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=15
        ) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        return type(e).__name__


def fetch(url: str) -> int | str:
    headers = {"User-Agent": "Mozilla/5.0 (site-check)"}
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(url, method=method, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status
        except urllib.error.HTTPError as e:
            if method == "HEAD" and e.code in {403, 405, 404, 501, 503}:
                continue
            if e.code in {429, 503} and url.startswith("https://github.com/"):
                time.sleep(2)
                return fetch_once(url, headers)
            return e.code
        except Exception as e:
            if method == "HEAD":
                continue
            return type(e).__name__
    return "unreachable"


def check_external(external: dict[str, set[str]]):
    with ThreadPoolExecutor(max_workers=6) as pool:
        for url, status in zip(external, pool.map(fetch, external)):
            where = ", ".join(sorted(external[url]))
            if isinstance(status, int) and status < 400:
                continue
            if status in BOT_BLOCKED:
                warn(where, f"{status} (likely bot-blocked, check by hand) -> {url}")
            else:
                fail(where, f"external link {status} -> {url}")


def check_dead():
    referenced: set[Path] = set()
    files = list(walk())
    names = {f.name for f in files} | {
        f.with_suffix(".html").name for f in files if f.suffix == ".md"
    }
    for path in files:
        if path.suffix not in TEXT_EXTS or path.name.endswith(".min.js"):
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        self_path = path.resolve()
        for token in set(PATH_TOKEN.findall(text)):
            if "://" in token or token.rsplit("/", 1)[-1] not in names:
                continue
            for base in (path.parent, path.parent / "_child", ROOT):
                p = (
                    (ROOT / token.lstrip("/"))
                    if token.startswith("/")
                    else (base / token)
                )
                p = p.resolve()
                if p != self_path:
                    referenced.add(p)
                    if p.suffix == ".html":
                        referenced.add(p.with_suffix(".md"))
    for d, dirnames, filenames in walk(include_dirs=True):
        if not dirnames and not filenames:
            fail("dead", f"empty directory {rel(d)}")
        for f in filenames:
            p = (d / f).resolve()
            if f in NEVER_DEAD or f == "thumbnail.webp" or p in referenced:
                continue
            if is_render_artifact(p):
                warn("dead", f"stray render output {rel(p)} (delete it)")
                continue
            fail("dead", f"unreferenced file {rel(p)}")


def main():
    ap = argparse.ArgumentParser(description="Is this website complete?")
    ap.add_argument(
        "--check-dead-links",
        action="store_true",
        help="also fetch external links over the network",
    )
    ap.add_argument(
        "--check-unreferenced-files",
        action="store_true",
        help="also flag files and empty directories nothing references",
    )
    args = ap.parse_args()

    check_sections()
    check_projects()
    check_descriptions()
    check_about()
    nav = check_config()
    external = collect_links(nav)
    if args.check_dead_links:
        check_external(external)
    if args.check_unreferenced_files:
        check_dead()

    for w in sorted(set(warnings)):
        print(f"WARN  {w}")
    for f in sorted(set(failures)):
        print(f"FAIL  {f}")
    print(f"\n{len(set(failures))} failures, {len(set(warnings))} warnings")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
