#!/usr/bin/env python3
"""Rebuild applications.html for Ahsan's apps site.

- Keeps the curated order in applications-catalog.json:
  Pixel Interactor, Entertainment, Sanctuaries, Other tools, Academic.
- Looks only at PUBLIC repositories of the owner (the public API never lists private ones).
- Copies public APK release assets into downloads/, so each Android link is a
  GitHub Pages URL ending in .apk.
- Adds newly published public browser apps and public APK releases at the end of
  the section they best fit.
- Leaves out briefs, reports, design-only repositories, document pages and
  GitHub repository or release pages.
- Rewrites any GitHub release or repository link on index.html to the direct
  Pages APK link.
"""
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CATALOG = os.path.join(ROOT, "applications-catalog.json")
DOWNLOADS = os.path.join(ROOT, "downloads")
PAGE = os.path.join(ROOT, "applications.html")
INDEX = os.path.join(ROOT, "index.html")
API = "https://api.github.com"
MAX_APK_BYTES = 100 * 1024 * 1024  # GitHub rejects files of 100 MB or more.
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


def log(msg):
    print(msg, flush=True)


def fetch(url, api=False, timeout=120):
    headers = {"User-Agent": "ahsan-apps-updater"}
    if api:
        headers["Accept"] = "application/vnd.github+json"
        if TOKEN:
            headers["Authorization"] = "Bearer " + TOKEN
    req = urllib.request.Request(url, headers=headers)
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read(), resp.geturl()
        except urllib.error.HTTPError:
            raise
        except Exception as e:  # network hiccup: try again
            last = e
            time.sleep(3 * (attempt + 1))
    raise last


def api_json(path):
    _, body, _ = fetch(API + path, api=True)
    return json.loads(body)


def public_repos(owner):
    repos, page = [], 1
    while True:
        batch = api_json(f"/users/{owner}/repos?per_page=100&type=owner&page={page}")
        repos.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    # Belt and braces: never use anything that is not public.
    return [r for r in repos if not r.get("private") and r.get("visibility", "public") == "public"]


def releases(owner, repo):
    try:
        rels = api_json(f"/repos/{owner}/{repo}/releases?per_page=100")
    except urllib.error.HTTPError as e:
        log(f"  could not read releases for {repo}: {e}")
        return []
    rels = [r for r in rels if not r.get("draft")]
    rels.sort(key=lambda r: r.get("published_at") or r.get("created_at") or "", reverse=True)
    return rels


def apk_assets(rels):
    """Newest APK per file name, newest release first."""
    seen, out = set(), []
    for rel in rels:
        for a in rel.get("assets", []):
            name = a.get("name", "")
            if name.lower().endswith(".apk") and name not in seen:
                seen.add(name)
                out.append({"name": name, "size": a.get("size"), "digest": a.get("digest"),
                            "url": a.get("browser_download_url"), "tag": rel.get("tag_name")})
    return out


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def is_apk(path):
    try:
        with open(path, "rb") as f:
            return f.read(2) == b"PK"
    except OSError:
        return False


def ensure_apk(asset, filename):
    """Make sure downloads/<filename> holds this asset. Returns True if usable."""
    os.makedirs(DOWNLOADS, exist_ok=True)
    dest = os.path.join(DOWNLOADS, filename)
    if os.path.exists(dest) and is_apk(dest):
        if asset.get("digest"):
            if sha256(dest) == asset["digest"]:
                return True
        elif asset.get("size") == os.path.getsize(dest):
            return True
    if asset.get("size") and asset["size"] >= MAX_APK_BYTES:
        log(f"  SKIP {filename}: {asset['size']} bytes is over the 100 MB GitHub file limit")
        return os.path.exists(dest) and is_apk(dest)
    log(f"  downloading {asset['name']} from release {asset['tag']}")
    try:
        _, body, _ = fetch(asset["url"])
    except Exception as e:  # keep the old copy if the download fails
        log(f"  download failed for {filename}: {e}")
        return os.path.exists(dest) and is_apk(dest)
    if body[:2] != b"PK":
        log(f"  SKIP {filename}: downloaded file is not an APK")
        return os.path.exists(dest) and is_apk(dest)
    if asset.get("size") and len(body) != asset["size"]:
        log(f"  SKIP {filename}: size {len(body)} does not match release size {asset['size']}")
        return os.path.exists(dest) and is_apk(dest)
    tmp = dest + ".part"
    with open(tmp, "wb") as f:
        f.write(body)
    os.replace(tmp, dest)
    return True


def page_ok(url):
    try:
        status, body, final = fetch(url, timeout=40)
    except Exception:
        return False, ""
    text = body[:200000].decode("utf-8", "replace")
    return status == 200 and "github.com" not in final.split("/")[2], text


def looks_excluded(repo, text, cat):
    name = repo["name"].lower()
    if name in cat["excludeRepos"]:
        return cat["excludeRepos"][name]
    for p in cat["excludeNamePatterns"]:
        if p in name:
            return f"name contains '{p}'"
    desc = (repo.get("description") or "").lower()
    low = text.lower()
    title = re.search(r"<title>(.*?)</title>", low, re.S)
    title = title.group(1) if title else ""
    for p in cat["excludeTextPatterns"]:
        if p in desc or p in title:
            return f"described as '{p}'"
    if "copy whole brief" in low or "copy the brief" in low:
        return "a copy-button brief page"
    return None


def section_for(repo, text):
    blob = " ".join([repo["name"], repo.get("description") or "", text[:20000]]).lower()
    if "pixel interactor" in blob or repo["name"].startswith("pixel-interactor"):
        return "Pixel Interactor"
    if re.search(r"sanctuar|meditat|soundscape|sleep|relax", blob):
        return "Sanctuaries"
    if re.search(r"\bgame|chess|cricket|rac(e|ing)|poker|tennis|golf|archery|battle|playable", blob):
        return "Entertainment"
    if re.search(r"history|lecture|audiobook|course|study|studies|maths|mathematic|library|atlas|academic|sermon|documentary", blob):
        return "Academic"
    return "Other tools"


def title_for(repo, text):
    m = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
    t = html.unescape(m.group(1)).strip() if m else ""
    if not t:
        t = (repo.get("description") or repo["name"]).split(":")[0].strip()
    return re.sub(r"\s+", " ", t)[:120]


def safe_name(name):
    return re.sub(r"[^A-Za-z0-9._-]", "-", name)


def main():
    cat = json.load(open(CATALOG, encoding="utf-8"))
    owner = cat["owner"]
    base = cat["pagesBase"]
    entries = cat["entries"]
    repos = public_repos(owner)
    by_name = {r["name"]: r for r in repos}
    log(f"{len(repos)} public repositories")

    rel_cache = {}

    def rels_for(name):
        if name not in rel_cache:
            rel_cache[name] = releases(owner, name)
        return rel_cache[name]

    # 1. Curated Android entries: refresh the APK from the public release.
    listed = []
    hosted = {}  # repo -> list of hosted filenames
    for e in entries:
        e = dict(e)
        if e["kind"] == "android":
            repo = e["repo"]
            if repo not in by_name:
                log(f"  {repo} is not a public repository; leaving it off")
                continue
            assets = apk_assets(rels_for(repo))
            asset = next((a for a in assets if a["name"] == e.get("sourceAsset", e["asset"])), None)
            filename = e.get("file", e["asset"])
            if asset is None:
                log(f"  release asset for {repo} not found; using the copy already hosted")
                ok = os.path.exists(os.path.join(DOWNLOADS, filename)) and is_apk(os.path.join(DOWNLOADS, filename))
            else:
                ok = ensure_apk(asset, filename)
            if not ok:
                log(f"  no usable APK for {e['title']}; leaving it off")
                continue
            e["url"] = base + "downloads/" + filename
            hosted.setdefault(repo, []).append(filename)
        listed.append(e)

    known_repos = {e["repo"] for e in entries} | set(cat["excludeRepos"])
    known_urls = {e.get("url") for e in entries}

    # 2. Discover new public applications.
    discovered = []
    for repo in sorted(repos, key=lambda r: r.get("created_at") or ""):
        name = repo["name"]
        if repo.get("archived") or repo.get("fork"):
            continue
        assets = apk_assets(rels_for(name)) if name not in known_repos or name in hosted else []
        if name in known_repos:
            # Known repo: pick up an extra, newer APK file name if one appears.
            if name in hosted:
                for a in apk_assets(rels_for(name)):
                    if a["name"] in hosted[name] or any(x.get("asset") == a["name"] or x.get("sourceAsset") == a["name"] for x in entries):
                        continue
                    fname = safe_name(a["name"])
                    if os.path.exists(os.path.join(DOWNLOADS, fname)) and fname not in hosted[name]:
                        fname = safe_name(name + "-" + a["name"])
                    if ensure_apk(a, fname):
                        sec = next(x["section"] for x in entries if x["repo"] == name)
                        discovered.append({"section": sec, "title": f"{title_for(repo, '')}, Android APK, release {a['tag']}",
                                           "kind": "android", "repo": name, "url": base + "downloads/" + fname})
            continue
        if name in cat["excludeRepos"] or any(p in name.lower() for p in cat["excludeNamePatterns"]):
            continue
        site = f"https://{owner}.github.io/{name}/"
        ok, text = (False, "")
        if repo.get("has_pages"):
            ok, text = page_ok(site)
        reason = looks_excluded(repo, text, cat)
        if reason:
            log(f"  leaving out {name}: {reason}")
            continue
        added = False
        if ok and site not in known_urls:
            discovered.append({"section": section_for(repo, text), "title": title_for(repo, text),
                               "kind": "browser", "repo": name, "url": site})
            added = True
        for a in assets:
            fname = safe_name(a["name"])
            if os.path.exists(os.path.join(DOWNLOADS, fname)):
                fname = safe_name(name + "-" + a["name"])
            if ensure_apk(a, fname):
                label = title_for(repo, text) if ok else (repo.get("description") or name).split(":")[0].strip()
                discovered.append({"section": section_for(repo, text), "title": f"{label}, Android APK, release {a['tag']}",
                                   "kind": "android", "repo": name, "url": base + "downloads/" + fname})
                added = True
        if not added:
            log(f"  {name}: no public browser app or APK release found")

    for d in discovered:
        log(f"  new: {d['section']} | {d['title']} | {d['url']}")
    all_entries = listed + discovered

    # 3. Write the page.
    page = render(cat, all_entries)
    old = open(PAGE, encoding="utf-8").read() if os.path.exists(PAGE) else None
    if old is not None:
        strip = lambda t: re.sub(r"Last updated [^.]*?, Europe/London\.", "", t)
        if strip(old) == strip(page):
            page = old
    if page != old:
        open(PAGE, "w", encoding="utf-8").write(page)
        log("applications.html updated")
    else:
        log("applications.html unchanged")

    # 4. Keep index.html pointing at the direct APK files.
    fix_index(owner, base, all_entries)


def render(cat, entries):
    now = datetime.now(ZoneInfo("Europe/London"))
    stamp = f"{now.day} {now.strftime('%B %Y')}"
    out = []
    w = out.append
    w("<!DOCTYPE html>")
    w('<html lang="en-GB">')
    w("<head>")
    w('  <meta charset="utf-8">')
    w('  <meta name="viewport" content="width=device-width, initial-scale=1">')
    w('  <title>Your applications, Pixel Interactor first</title>')
    w('  <meta name="description" content="Ahsan\'s applications only: browser apps, and Android apps as direct APK downloads.">')
    w("  <style>")
    w("    body { margin: 0 auto; max-width: 44rem; padding: 1.5rem 1.25rem 3rem; background: #f6f0e4; color: #1c1612;")
    w('      font-family: Georgia, "Palatino Linotype", Palatino, "Times New Roman", serif; font-size: 1.125rem; line-height: 1.7; }')
    w("    h1, h2 { color: #3b2218; line-height: 1.3; }")
    w("    h1 { font-size: 2rem; margin: 0 0 0.75rem; }")
    w("    h2 { font-size: 1.5rem; margin: 2.2rem 0 0.75rem; padding-top: 0.6rem; border-top: 1px solid #c4b59a; }")
    w("    p, ul, ol { margin: 0 0 1rem; }")
    w("    ul, ol { padding-left: 1.25rem; }")
    w("    li { margin: 0.55rem 0; }")
    w("    a { color: #6b2a1f; }")
    w("    a:visited { color: #4a3048; }")
    w("    a:focus { outline: 3px solid #1c1612; outline-offset: 3px; }")
    w("    .note { background: #efe6d4; border: 1px solid #c4b59a; padding: 0.9rem 1rem; margin: 1.1rem 0 1.4rem; }")
    w("  </style>")
    w("</head>")
    w("<body>")
    w("  <h1>Your applications, Pixel Interactor first</h1>")
    w(f"  <p>Your applications only: browser apps, and Android apps as direct download links. No briefs and no reports. Last updated {stamp}, Europe/London.</p>")
    w('  <section class="note" aria-labelledby="install-heading">')
    w('    <h2 id="install-heading" style="border:0;margin-top:0;padding-top:0">How to install an Android app</h2>')
    w("    <p>Android apps are the links marked Android APK. Their address ends in .apk.</p>")
    w("    <ol>")
    w("      <li>Tap the link whose address ends in .apk. The file downloads.</li>")
    w("      <li>Open the Files app, open Downloads, and tap the file whose name ends in .apk.</li>")
    w("      <li>If Android says installs are not allowed, allow this source, then tap Install, then Open.</li>")
    w("    </ol>")
    w("    <p>If the saved file ends in .mht, it is not the app. Go back and tap the link whose address ends in .apk.</p>")
    w("    <p>Browser apps need no installing. Tap the link and the app opens.</p>")
    w("  </section>")
    w('  <nav aria-labelledby="contents-heading">')
    w('    <h2 id="contents-heading">Contents</h2>')
    w("    <ul>")
    for s in cat["sections"]:
        w(f'      <li><a href="#{slug(s)}">{html.escape(s)}</a></li>')
    w("    </ul>")
    w("  </nav>")
    for s in cat["sections"]:
        w(f'  <h2 id="{slug(s)}">{html.escape(s)}</h2>')
        w("  <ul>")
        for e in entries:
            if e["section"] != s:
                continue
            label = e["title"]
            if e["kind"] == "android" and "apk" not in label.lower():
                label += ", Android APK"
            w(f'    <li><a href="{html.escape(e["url"])}">{html.escape(label)}</a></li>')
        w("  </ul>")
    w('  <p><a href="./">The full apps list, with briefs and reports</a>.</p>')
    w("</body>")
    w("</html>")
    return "\n".join(out) + "\n"


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def fix_index(owner, base, entries):
    if not os.path.exists(INDEX):
        return
    text = open(INDEX, encoding="utf-8").read()
    orig = text
    android = [e for e in entries if e["kind"] == "android"]
    by_repo = {}
    for e in android:
        by_repo.setdefault(e["repo"], e["url"])
    files = {os.path.basename(e["url"]): e["url"] for e in android}

    def repl(m):
        repo, rest = m.group(1), m.group(2) or ""
        fname = rest.rsplit("/", 1)[-1]
        if fname in files:
            return 'href="' + files[fname] + '"'
        if repo in by_repo and ((rest or "") == "" or "/releases" in (rest or "")):
            return 'href="' + by_repo[repo] + '"'
        return m.group(0)

    text = re.sub(r'href="https://github\.com/' + re.escape(owner) + r'/([^/"]+)(/[^"]*)?"', repl, text)
    if text != orig:
        open(INDEX, "w", encoding="utf-8").write(text)
        log("index.html links updated")
    else:
        log("index.html unchanged")


if __name__ == "__main__":
    sys.exit(main())
