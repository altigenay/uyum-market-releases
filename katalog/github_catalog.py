#!/usr/bin/env python3
"""
GitHub Releases'tan yayınlanan Android uygulamaları (build_catalog.py bunu çağırır).

Kaynaklar:
  1. Obtainium'un topluluk listesi (apps.obtainium.imranr.dev): paket adı + GitHub adresi hazır.
  2. Elle eklenenler (EXTRA): ReVanced'ın kendi uygulamaları, Cromite, Uyum Market'in seçtikleri.
  3. GitHub taraması: Android konu etiketli, lisanslı, en az MIN_STARS yıldızlı, son sürümünde APK olan projeler.

Her projenin son (ön sürüm olmayan) sürümündeki APK'lar apkmeta.py ile indirilmeden okunur: paket, sürüm kodu,
Android/işlemci uyumu, imza. Sonuçlar gh_apk_cache.json'da saklanır (aynı dosya bir daha okunmaz).
Başkasının uygulamasının değiştirilmiş kopyaları (ReVanced ile yamalanmış YouTube vb.) alınmaz.

Çıktı: {paket: {"meta": {...}, "variants": [...], "tier": 1|2, "repo": "sahip/proje"}}
"""
import concurrent.futures as cf
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import apkmeta

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "gh_apk_cache.json")
UA = "Mozilla/5.0 (X11; Linux x86_64) UyumMarketCatalog/5.0"
MIN_STARS = 100
OBTAINIUM = "ImranR98/apps.obtainium.imranr.dev"

EXTRA = [
    "ReVanced/revanced-manager", "ReVanced/GmsCore", "uazo/cromite",
    "yuliskov/SmartTube", "bravepipeproject/BravePipe", "TeamNewPipe/NewPipe", "videolan/vlc-android",
    "anthonycr/Lightning-Browser", "altigenay/basic-file-manager",
]
TOPICS = ["android", "android-app", "android-application", "fdroid", "f-droid", "apk", "kotlin-android",
          "jetpack-compose", "material-you", "foss", "privacy", "flutter-app", "android-tv", "launcher",
          "open-source-android-app", "material-design", "youtube-client", "music-player", "emulator"]
STAR_RANGES = ["100..199", "200..399", "400..799", "800..1999", "2000..4999", ">=5000"]

# Başkasının uygulamasının değiştirilmiş kopyaları ve kapalı kaynak büyük uygulamaların paket adları.
BLOCK_PREFIX = (
    "app.revanced.android.", "app.rvx.", "anddea.", "com.google.android.", "com.google.", "com.android.vending",
    "com.spotify.", "com.instagram.", "com.whatsapp", "com.facebook.", "com.twitter.", "com.zhiliaoapp.",
    "com.ss.android.", "com.snapchat.", "tv.twitch.", "com.netflix.", "com.reddit.frontpage", "com.discord",
    "com.mgoogle.", "com.vanced.", "com.microsoft.", "com.amazon.", "com.disney.", "com.duolingo",
    "org.telegram.messenger", "com.truecaller", "com.supercell.", "com.mojang.", "com.roblox.",
)
BAD_ASSET = re.compile(r"debug|unsigned|test|\.apks$|\.xapk$", re.I)


ALLOW = {"app.revanced.android.gms"}          # ReVanced'ın kendi açık kaynak GmsCore'u


def blocked(pkg):
    return pkg not in ALLOW and any(pkg == p.rstrip(".") or pkg.startswith(p) for p in BLOCK_PREFIX)


def token():
    t = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if t:
        return t
    try:
        r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except Exception:                               # noqa: BLE001
        pass
    try:                                            # eski gh: jeton ayar dosyasında
        txt = open(os.path.expanduser("~/.config/gh/hosts.yml")).read()
        m = re.search(r"oauth_token:\s*(\S+)", txt)
        return m.group(1) if m else ""
    except Exception:                               # noqa: BLE001
        return ""


def http(url, data=None, tok=None, timeout=60):
    h = {"User-Agent": UA}
    if tok:
        h["Authorization"] = "bearer " + tok
    req = urllib.request.Request(url, data=data, headers=h)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:                      # noqa: BLE001
            last = e
            time.sleep(3 * (attempt + 1))
    raise last


def gql(tok, query):
    """GraphQL sorgusu. Saatlik sınıra takılınca bekleyip sürdürür (Actions jetonu: 1000 puan/saat)."""
    body = json.dumps({"query": query}).encode()
    for attempt in range(30):
        try:
            req = urllib.request.Request("https://api.github.com/graphql", data=body,
                                         headers={"User-Agent": UA, "Authorization": "bearer " + tok})
            with urllib.request.urlopen(req, timeout=90) as r:
                d = json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 502, 503):
                wait = int(e.headers.get("Retry-After") or 0) or (120 if e.code != 502 else 10)
                print(f"[github] sınır/hata {e.code}: {wait} sn bekleniyor", flush=True)
                time.sleep(wait)
                continue
            raise
        except Exception:                           # noqa: BLE001
            time.sleep(10)
            continue
        if "errors" in d and not d.get("data"):
            msg = str(d["errors"])[:200]
            if "rate limit" in msg.lower() or "abuse" in msg.lower() or "secondary" in msg.lower():
                print("[github] saatlik sınır: 5 dk bekleniyor", flush=True)
                time.sleep(300)
                continue
            raise RuntimeError(msg)
        return d["data"]
    raise RuntimeError("GraphQL: deneme sınırı aşıldı")


REPO_FIELDS = """nameWithOwner description stargazerCount isArchived isFork
  licenseInfo { spdxId } owner { avatarUrl }
  latestRelease { tagName releaseAssets(first: 25) { nodes { name downloadUrl size } } }"""


def obtainium():
    """Obtainium listesi: {sahip/proje: {"id","name","icon","desc","cats"}}."""
    out = {}
    try:
        tree = json.loads(http("https://api.github.com/repos/%s/git/trees/HEAD?recursive=1" % OBTAINIUM))
    except Exception as e:                          # noqa: BLE001
        print("[github] Obtainium listesi alınamadı:", e, file=sys.stderr)
        return out
    paths = [t["path"] for t in tree.get("tree", []) if re.match(r"public/data/apps/.+\.json$", t["path"])]

    def one(path):
        try:
            return json.loads(http("https://raw.githubusercontent.com/%s/HEAD/%s" % (OBTAINIUM, path)))
        except Exception:                           # noqa: BLE001
            return None
    with cf.ThreadPoolExecutor(12) as pool:
        for d in pool.map(one, paths):
            if not d:
                continue
            confs = d.get("configs") or ([d["config"]] if d.get("config") else [])
            for c in confs:
                m = re.match(r"https?://github\.com/([^/]+/[^/#?]+)", c.get("url") or "")
                pid = c.get("id") or ""
                if not m or not pid or blocked(pid):
                    continue
                desc = d.get("description") or {}
                out.setdefault(m.group(1).removesuffix(".git"), {
                    "id": pid, "name": c.get("name") or "", "icon": d.get("icon") or "",
                    "desc": desc.get("en") if isinstance(desc, dict) else str(desc or ""),
                })
    print(f"[github] Obtainium: {len(out)} proje", flush=True)
    return out


def by_name(tok, repos):
    """Adı bilinen projeler (50'şerli GraphQL sorguları)."""
    out = {}
    repos = list(repos)
    for i in range(0, len(repos), 40):
        parts = []
        for j, r in enumerate(repos[i:i + 40]):
            owner, name = r.split("/", 1)
            parts.append('r%d: repository(owner: %s, name: %s) { %s }' % (j, json.dumps(owner), json.dumps(name),
                                                                         REPO_FIELDS))
        try:
            d = gql(tok, "{ %s }" % " ".join(parts))
        except Exception as e:                      # noqa: BLE001
            print("[github] sorgu hatası:", str(e)[:150], file=sys.stderr)
            continue
        for v in d.values():
            if v:
                out[v["nameWithOwner"]] = v
    return out


def discover(tok):
    """Konu etiketleri × yıldız aralıkları ile tarama (her sorgu en çok 1000 sonuç verir).
    Yerelde sonuç 12 saat saklanır (deneme çalıştırmaları için); Actions her gün baştan tarar."""
    keep = os.path.join(os.environ.get("CATALOG_CACHE", os.path.join(HERE, ".cache")), "gh_discover.json")
    if os.path.exists(keep) and time.time() - os.path.getmtime(keep) < 12 * 3600:
        return json.load(open(keep))
    out = _discover(tok)
    try:
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        json.dump(out, open(keep, "w"))
    except Exception:                               # noqa: BLE001
        pass
    return out


def _discover(tok):
    out = {}
    for topic in TOPICS:
        for stars in STAR_RANGES:
            q = "topic:%s stars:%s archived:false fork:false" % (topic, stars)
            cursor = None
            for _ in range(10):
                after = ', after: %s' % json.dumps(cursor) if cursor else ""
                try:
                    d = gql(tok, '{ search(query: %s, type: REPOSITORY, first: 100%s) { pageInfo { hasNextPage endCursor }'
                                 ' nodes { ... on Repository { %s } } } }' % (json.dumps(q), after, REPO_FIELDS))
                except Exception as e:              # noqa: BLE001
                    print("[github] tarama hatası:", q, str(e)[:120], file=sys.stderr)
                    break
                s = d["search"]
                for v in s["nodes"]:
                    if v and v.get("latestRelease") and v.get("licenseInfo"):
                        out[v["nameWithOwner"]] = v
                if not s["pageInfo"]["hasNextPage"]:
                    break
                cursor = s["pageInfo"]["endCursor"]
        print(f"[github] tarama: topic:{topic} → toplam {len(out)} proje", flush=True)
    return out


def apk_assets(v):
    rel = v.get("latestRelease") or {}
    assets = [a for a in ((rel.get("releaseAssets") or {}).get("nodes") or [])
              if a["name"].lower().endswith(".apk") and not BAD_ASSET.search(a["name"])]
    return assets[:10]


def collect():
    tok = token()
    if not tok:
        print("[github] jeton yok (GITHUB_TOKEN / gh auth): atlandı", file=sys.stderr)
        return {}
    cache = {}
    if os.path.exists(CACHE):
        cache = json.load(open(CACHE, encoding="utf-8"))
    obt = obtainium()
    named = by_name(tok, set(obt) | set(EXTRA))
    found = {} if os.environ.get("NO_GH_DISCOVER") else discover(tok)
    repos = {}
    for name, v in found.items():
        repos[name] = (v, 2)
    for name, v in named.items():
        repos[name] = (v, 1)                        # Obtainium / elle eklenen: daha güvenilir
    jobs = []
    for name, (v, tier) in repos.items():
        if v.get("isArchived") and tier == 2:
            continue
        for a in apk_assets(v):
            jobs.append((name, a))
    todo = [(n, a) for n, a in jobs if "p" not in cache.get(a["downloadUrl"], {})
            or "lb" not in cache[a["downloadUrl"]]]   # hatalılar ve TV bilgisi olmayan eski kayıtlar yeniden okunur
    print(f"[github] {len(repos)} proje, {len(jobs)} APK; okunacak yeni: {len(todo)}", flush=True)
    lock = threading.Lock()
    done = [0]

    def read(job):
        name, a = job
        try:
            meta = apkmeta.inspect(a["downloadUrl"], a.get("size") or 0)
        except Exception as e:                      # noqa: BLE001
            meta = {"err": str(e)[:80]}
        with lock:
            cache[a["downloadUrl"]] = meta
            done[0] += 1
            if done[0] % 200 == 0:
                print(f"[github] {done[0]}/{len(todo)} APK okundu", flush=True)
                json.dump(cache, open(CACHE, "w", encoding="utf-8"))
    with cf.ThreadPoolExecutor(16) as pool:
        list(pool.map(read, todo))
    live = {a["downloadUrl"] for _, a in jobs}
    cache = {k: v for k, v in cache.items() if k in live}          # eski sürümlerin kayıtları atılır
    json.dump(cache, open(CACHE, "w", encoding="utf-8"))

    out = {}
    for name, a in jobs:
        m = cache.get(a["downloadUrl"]) or {}
        pkg = m.get("p")
        if not pkg or blocked(pkg) or not m.get("v"):
            continue
        v, tier = repos[name]
        o = obt.get(name) or {}
        if o.get("id") and o["id"] != pkg and tier == 1:
            # Obtainium'daki paket başka (ör. proje birden çok uygulama yayınlıyor): yine de dosyanın kendi paketi
            pass
        e = out.get(pkg)
        if e and (e["tier"], -e["stars"]) < (tier, -(v.get("stargazerCount") or 0)) and e["repo"] != name:
            continue                                # aynı paketi yayınlayan daha güvenilir proje var
        if not e or e["repo"] != name:
            e = out[pkg] = {"repo": name, "tier": tier, "stars": v.get("stargazerCount") or 0, "variants": [],
                            "meta": {
                                "name": o.get("name") or name.split("/", 1)[1].replace("-", " "),
                                "summary": (v.get("description") or "")[:220],
                                "desc": o.get("desc") or v.get("description") or "",
                                "icon": o.get("icon") or ((v.get("owner") or {}).get("avatarUrl") or ""),
                                "license": ((v.get("licenseInfo") or {}).get("spdxId") or "").replace("NOASSERTION", ""),
                            }}
        e["variants"].append({"u": a["downloadUrl"], "r": "gh", "v": m["v"], "vn": m.get("vn") or "",
                              "m": m.get("m") or 1, "x": m.get("x") or 0, "ts": m.get("ts") or m.get("m") or 1,
                              "sz": m.get("sz") or a.get("size") or 0, "ab": m.get("ab") or [],
                              "sg": [m["sg"]] if m.get("sg") else [],
                              "tv": m.get("tv") or 0, "lb": m.get("lb") or 0})
    print(f"[github] {len(out)} uygulama (paket)", flush=True)
    return out


if __name__ == "__main__":
    r = collect()
    print(json.dumps({k: (v["repo"], len(v["variants"])) for k, v in list(r.items())[:20]}, indent=1))
