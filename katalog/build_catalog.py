#!/usr/bin/env python3
"""
Uyum Market kataloğunu üretir (iki tane: legacy = Android 4.4-8.1, modern = Android 9+).

Kaynaklar : Droid-ify'ın hazır depo listesi (F-Droid, IzzyOnDroid, geliştiricilerin kendi depoları);
            `index-v2.json`, yoksa `index-v1.jar`. Aynı uygulamanın farklı anahtarla imzalı sürümleri ayrı
            tutulur ("alt"): cihazda kurulu olanın imzasına uyan sürüm güncelleme olarak sunulur.
            Her gün GitHub Actions ile yeniden üretilir (DIST=klasör → catalog-<tür>.json.gz + catalog-meta.json).
Sürümler  : her paket için, desteklenen her cihaz tipinde (Android sürümü x işlemci türü)
            kurulabilecek EN YÜKSEK sürüm seçilir; bunların birleşimi "vs" listesinde saklanır.
            Uygulama açılışta kendi cihazına uyanı seçer (Catalog.java, aynı kural).
Çeviri    : Türkçe metni olmayan adlar/açıklamalar Google çeviri uç noktasıyla
            Türkçeye çevrilir; sonuçlar tools/translation_cache.json içinde saklanır
            (ikinci çalıştırmada aynı metin yeniden çevrilmez).
Çıktı     : app/src/main/assets/catalog.json
"""
import concurrent.futures as cf
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUTS = {
    "legacy": os.path.join(HERE, "..", "app", "src", "legacy", "assets", "catalog.json"),
    "modern": os.path.join(HERE, "..", "app", "src", "modern", "assets", "catalog.json"),
    "adb": os.path.join(HERE, "..", "app", "src", "adb", "assets", "catalog.json"),
}
CACHE = os.path.join(HERE, "translation_cache.json")

# Depolar: Droid-ify'ın hazır gelen depo listesi (beta/nightly/test depoları ve terk edilmiş Nanolx hariç).
# (etiket, görünen ad, adres, öncelik): öncelik küçük olan, aynı uygulamanın birden çok imzalı sürümü varken
# yeni kurulumda gösterilir. 0 = F-Droid, 1 = geliştiricinin kendi deposu, 2 = IzzyOnDroid, 3 = resmî olmayan.
# "ek" depolar (arşivler) yalnızca başka depoda olan uygulamalara eski Android için eski sürüm ekler.
REPOS = [
    ("fdroid", "F-Droid", "https://f-droid.org/repo", 0),
    ("fdroid-arsiv", "F-Droid Arşiv", "https://f-droid.org/archive", 0),
    ("guardian", "Guardian Project", "https://guardianproject.info/fdroid/repo", 1),
    ("guardian-arsiv", "Guardian Project Arşiv", "https://guardianproject.info/fdroid/archive", 1),
    ("izzy", "IzzyOnDroid", "https://apt.izzysoft.de/fdroid/repo", 2),
    ("microg", "microG", "https://microg.org/fdroid/repo", 1),
    ("netsyms", "Netsyms", "https://repo.netsyms.com/fdroid/repo", 1),
    ("molly", "Molly", "https://molly.im/fdroid/foss/fdroid/repo", 1),
    ("newpipe", "NewPipe", "https://archive.newpipe.net/fdroid/repo", 1),
    ("collabora", "Collabora Office", "https://www.collaboraoffice.com/downloads/fdroid/repo", 1),
    ("kde", "KDE", "https://cdn.kde.org/android/stable-releases/fdroid/repo", 1),
    ("kde-nightly", "KDE Nightly", "https://cdn.kde.org/android/fdroid/repo", 3),
    ("calyx", "CalyxOS", "https://calyxos.gitlab.io/calyx-fdroid-repo/fdroid/repo", 1),
    ("fedilab", "Fedilab", "https://fdroid.fedilab.app/repo", 1),
    ("nethunter", "Kali NetHunter", "https://store.nethunter.com/repo", 1),
    ("patched", "Patched Apps", "https://thecapslock.gitlab.io/fdroid-patched-apps/fdroid/repo", 3),
    ("bitwarden", "Bitwarden", "https://mobileapp.bitwarden.com/fdroid/repo", 1),
    ("briar", "Briar", "https://briarproject.org/fdroid/repo", 1),
    ("wind", "Wind Project", "https://guardianproject-wind.s3.amazonaws.com/fdroid/repo", 1),
    ("threema", "Threema Libre", "https://releases.threema.ch/fdroid/repo", 1),
    ("session", "Session", "https://fdroid.getsession.org/fdroid/repo", 1),
    ("cromite", "Cromite", "https://www.cromite.org/fdroid/repo", 1),
    ("twinhelix", "TwinHelix", "https://fdroid.twinhelix.com/fdroid/repo", 1),
    ("typeblog", "PeterCxy", "https://fdroid.typeblog.net", 3),
    ("spiritcroc", "SpiritCroc", "https://s2.spiritcroc.de/fdroid/repo", 1),
    ("cryptomator", "Cryptomator", "https://static.cryptomator.org/android/fdroid/repo", 1),
    ("zimbelstern", "Zimbelstern", "https://zimbelstern.eu/fdroid/repo", 1),
    ("simplex", "SimpleX Chat", "https://app.simplex.chat/fdroid/repo", 1),
    ("monerujo", "Monerujo", "https://f-droid.monerujo.io/fdroid/repo", 1),
    ("cakelabs", "Cake Labs", "https://fdroid.cakelabs.com/fdroid/repo", 1),
    ("futo", "FUTO", "https://app.futo.org/fdroid/repo", 1),
    ("mm20", "MM20", "https://fdroid.mm20.de/repo", 1),
    ("breezy", "Breezy Weather", "https://breezy-weather.github.io/fdroid-repo/fdroid/repo", 1),
    ("keyguard", "Keyguard", "https://gh.artemchep.com/keyguard-repo-fdroid/repo", 1),
    ("divest", "DivestOS", "https://f5a.torus.icu/fdroid/repo", 3),
    ("purplei2p", "PurpleI2P", "https://fdroid.i2pd.xyz/fdroid/repo", 1),
    ("ironfox", "IronFox", "https://fdroid.ironfoxoss.org/fdroid/repo", 1),
    ("tca", "Total Commander", "https://raw.githubusercontent.com/chrisgch/tca/master/fdroid/repo", 1),
    ("brave", "Brave", "https://brave-browser-apk-release.s3.brave.com/fdroid/repo", 1),
]
SUPPLEMENT = {"fdroid-arsiv", "guardian-arsiv"}
TIER = {r[0]: r[3] for r in REPOS}
GH_REPO = {}          # paket → GitHub projesi (görünen kaynak adı için)
# Cihaz tipleri: Android sürümleri x işlemci (ABI) profilleri. Her biri için en iyi sürüm seçilir.
SDKS = {"legacy": [19, 21, 22, 23, 24, 25, 26, 27], "modern": [28, 29, 30, 31, 32, 33, 34, 35, 36],
        "adb": [21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36]}     # ADB sürümü: Android 5.0+
ABI_PROFILES = [
    ["armeabi-v7a", "armeabi"],
    ["arm64-v8a", "armeabi-v7a", "armeabi"],
    ["arm64-v8a"],
    ["x86", "armeabi-v7a", "armeabi"],
    ["x86_64", "x86", "arm64-v8a", "armeabi-v7a", "armeabi"],
]


def min_target(sdk):
    """Android 14 targetSdk < 23, Android 15+ targetSdk < 24 olan APK'ları kurmaz."""
    return 24 if sdk >= 35 else 23 if sdk >= 34 else 0


def fits(var, sdk, abis):
    if var["m"] > sdk or (var["x"] and var["x"] < sdk) or var["ts"] < min_target(sdk):
        return False
    return not var["ab"] or any(a in abis for a in var["ab"])
DESC_LIMIT = 2200          # çevrilecek açıklama uzunluğu
CHUNK = 1800               # tek çeviri isteğindeki karakter sınırı
WORKERS = 3

UA = "Mozilla/5.0 (X11; Linux x86_64) UyumMarketCatalog/4.0"

_lock = threading.Lock()
_cache = {}
_stats = {"hit": 0, "req": 0, "fail": 0}


CURL = "/usr/bin/curl"


def _curl(url, timeout):
    """Büyük dosyalarda urllib'e göre çok daha güvenilir."""
    if not os.path.exists(CURL):
        raise RuntimeError("curl yok")
    import subprocess
    r = subprocess.run([CURL, "-sL", "--max-time", str(timeout), "-A", UA, url],
                       capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("curl rc=%s %s" % (r.returncode, r.stderr[:200]))
    return r.stdout


def http_get(url, timeout=600, retries=3):
    last = None
    for attempt in range(retries):
        try:
            return _curl(url, timeout)
        except Exception as e:                     # noqa: BLE001
            last = e
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:                     # noqa: BLE001
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise last


# ---------------------------------------------------------------- çeviri ----
def gtranslate(text, src):
    """clients5 uç noktası (gtx'in 429 verdiği durumlarda da çalışır)."""
    out = []
    for i in range(0, len(text), CHUNK):
        part = text[i:i + CHUNK]
        data = urllib.parse.urlencode({
            "q": part, "sl": src or "auto", "tl": "tr", "client": "dict-chrome-ex",
        }).encode("utf-8")
        url = "https://clients5.google.com/translate_a/t?client=dict-chrome-ex"
        raw = None
        last = None
        for attempt in range(6):
            try:
                req = urllib.request.Request(url, data=data,
                                             headers={"User-Agent": UA,
                                                      "Content-Type": "application/x-www-form-urlencoded"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    raw = r.read().decode("utf-8")
                break
            except Exception as e:                 # noqa: BLE001
                last = e
                time.sleep(2.0 * (attempt + 1))
        if raw is None:
            raise last if last else RuntimeError("çeviri yanıtı yok")
        parsed = json.loads(raw)
        if isinstance(parsed, list) and parsed and isinstance(parsed[0], list):
            # [["çeviri","kaynak dil"]] veya [[["çeviri",...]]]
            seg = parsed[0]
            if seg and isinstance(seg[0], list):
                out.append("".join(x[0] for x in seg if x and x[0]))
            else:
                out.append(seg[0] or "")
        elif isinstance(parsed, str):
            out.append(parsed)
        else:
            raise RuntimeError("beklenmeyen yanıt: " + raw[:80])
    return "".join(out)


def translate_batch(items):
    """items: [(key, text, src_lang)] → sözlük güncelle."""
    for key, text, src in items:
        if not text or not text.strip():
            continue
        with _lock:
            if key in _cache:
                _stats["hit"] += 1
                continue
        try:
            tr = gtranslate(text, src)
            with _lock:
                _cache[key] = tr
                _stats["req"] += 1
        except Exception as e:                      # noqa: BLE001
            with _lock:
                _stats["fail"] += 1
            print("  ! çeviri hatası:", key[:8], e, file=sys.stderr)


def tkey(text, src):
    return hashlib.sha1((src + "|" + text).encode("utf-8")).hexdigest()


def ensure_translations(jobs):
    """jobs: liste[(text, src)] → {text: türkçe}"""
    if os.path.exists(CACHE):
        try:
            with open(CACHE, encoding="utf-8") as f:
                _cache.update(json.load(f))
            print(f"[çeviri] önbellek: {len(_cache)} kayıt")
        except Exception as e:                      # noqa: BLE001
            print("[çeviri] önbellek okunamadı:", e)

    pending = []
    seen = set()
    for text, src in jobs:
        if not text:
            continue
        k = tkey(text, src)
        if k in _cache or k in seen:
            continue
        seen.add(k)
        pending.append((k, text, src))
    print(f"[çeviri] çevrilecek yeni metin: {len(pending)}")
    if os.environ.get("NO_TRANSLATE"):
        pending = []

    if pending:
        # uzun metinler önce: eşit dağılsın
        pending.sort(key=lambda x: -len(x[1]))
        with cf.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            list(pool.map(translate_batch, [pending[i::WORKERS] for i in range(WORKERS)]))
        with open(CACHE, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False)
        print(f"[çeviri] istek {_stats['req']}, önbellek isabeti {_stats['hit']}, "
              f"hata {_stats['fail']}, kayıt {len(_cache)}")

    return {text: _cache[tkey(text, src)] for text, src in jobs if tkey(text, src) in _cache}


# ------------------------------------------------------------------ veri ----
def pick_loc(d, prefer=("tr", "tr-TR", "en-US", "en-GB", "en")):
    if not isinstance(d, dict) or not d:
        return "", ""
    for k in prefer:
        v = d.get(k)
        if v:
            return v, k
    k = sorted(d.keys())[0]
    return d[k], k


def strip_html(s):
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</p>\s*<p>", "\n\n", s, flags=re.I)
    s = re.sub(r"<li[^>]*>", "\n• ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
    s = s.replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def screenshots_for(base, meta):
    """Tablet için en uygun ekran görüntüleri (önce sevenInch/tenInch, sonra phone)."""
    sc = (meta or {}).get("screenshots") or {}
    urls = []
    for kind in ("sevenInch", "tenInch", "phone", "tv"):
        block = sc.get(kind)
        if not block:
            continue
        for loc in ("tr", "tr-TR", "en-US", "en-GB"):
            entries = block.get(loc)
            if entries:
                urls.extend(base + e["name"] for e in entries if e.get("name"))
                break
        else:
            first = next(iter(block.values()), [])
            urls.extend(base + e["name"] for e in first if e.get("name"))
        if urls:
            break
    return urls[:8]


def icon_url(base, meta):
    icon = (meta or {}).get("icon")
    if isinstance(icon, dict):
        for loc in ("tr", "tr-TR", "en-US", "en-GB"):
            e = icon.get(loc)
            if e and e.get("name"):
                return base + e["name"]
        for e in icon.values():
            if isinstance(e, dict) and e.get("name"):
                return base + e["name"]
        return ""
    if isinstance(icon, str) and icon:
        return base + icon if icon.startswith("/") else base + "/" + icon
    return ""


def feature_graphic(base, meta):
    fg = (meta or {}).get("featureGraphic")
    if isinstance(fg, dict):
        for loc in ("tr", "tr-TR", "en-US", "en-GB"):
            e = fg.get(loc)
            if isinstance(e, dict) and e.get("name"):
                return base + e["name"]
        for e in fg.values():
            if isinstance(e, dict) and e.get("name"):
                return base + e["name"]
        return ""
    if isinstance(fg, str) and fg:
        return base + fg if fg.startswith("/") else base + "/" + fg
    return ""


CACHE_DIR = os.environ.get("CATALOG_CACHE", os.path.join(HERE, ".cache"))


def _v1_to_v2(base, d):
    """index-v1.json'u collect()'in okuduğu index-v2 biçimine çevirir (yalnızca kullanılan alanlar)."""
    out = {}
    for a in d.get("apps") or []:
        pkg = a.get("packageName")
        if not pkg:
            continue
        loc = a.get("localized") or {}
        meta = {"categories": a.get("categories") or [], "license": a.get("license") or ""}
        for field in ("name", "summary", "description"):
            m = {k: v[field] for k, v in loc.items() if isinstance(v, dict) and v.get(field)}
            if a.get(field) and "en-US" not in m:
                m["en-US"] = a[field]
            if m:
                meta[field] = m
        if a.get("icon"):
            meta["icon"] = {"en-US": {"name": "/icons/" + a["icon"]}}
        shots = {}
        for k, v in loc.items():
            files = (v or {}).get("phoneScreenshots") or []
            if files:
                shots[k] = [{"name": "/%s/%s/phoneScreenshots/%s" % (pkg, k, f)} for f in files]
        if shots:
            meta["screenshots"] = {"phone": shots}
        out[pkg] = {"metadata": meta, "versions": {}}
    for pkg, vers in (d.get("packages") or {}).items():
        if pkg not in out:
            out[pkg] = {"metadata": {}, "versions": {}}
        for v in vers:
            if not v.get("apkName"):
                continue
            out[pkg]["versions"][v.get("hash") or v["apkName"]] = {
                "file": {"name": "/" + v["apkName"], "size": v.get("size") or 0},
                "manifest": {
                    "versionCode": v.get("versionCode") or 0,
                    "versionName": v.get("versionName") or "",
                    "usesSdk": {"minSdkVersion": v.get("minSdkVersion") or 1,
                                "targetSdkVersion": v.get("targetSdkVersion") or v.get("minSdkVersion") or 1},
                    "maxSdkVersion": v.get("maxSdkVersion") or 0,
                    "nativecode": v.get("nativecode") or [],
                    "signer": {"sha256": [v["signer"]]} if v.get("signer") else {},
                },
            }
    r = d.get("repo") or {}
    return {"repo": {"name": r.get("name") or "", "address": r.get("address") or "",
                     "mirrors": [{"url": m} for m in r.get("mirrors") or []]},
            "packages": out}


def load_index(tag, base, timeout=600):
    local = os.path.join(CACHE_DIR, tag + "-v2.json")
    os.makedirs(CACHE_DIR, exist_ok=True)
    fresh = os.path.exists(local) and time.time() - os.path.getmtime(local) < 86400
    if fresh and os.path.getsize(local) > 50:
        print(f"[{tag}] yerel index kullanılıyor", flush=True)
        return json.loads(open(local, "rb").read().decode("utf-8"))
    try:
        idx = json.loads(http_get(base + "/index-v2.json", timeout, retries=2).decode("utf-8"))
        if not isinstance(idx, dict) or "packages" not in idx:
            raise ValueError("index-v2 değil")
    except Exception as e:                         # noqa: BLE001
        print(f"[{tag}] index-v2 yok ({str(e)[:60]}), index-v1.jar deneniyor", flush=True)
        jar = http_get(base + "/index-v1.jar", timeout, retries=2)
        idx = _v1_to_v2(base, json.loads(zipfile.ZipFile(io.BytesIO(jar)).read("index-v1.json")))
    try:
        open(local, "w", encoding="utf-8").write(json.dumps(idx, ensure_ascii=False))
    except Exception:                              # noqa: BLE001
        pass
    return idx


SKIP_URL = re.compile(r"nightly|beta|testing|experimental|canary|alpha|debug|/dev\b|-dev\b|archive|\.onion", re.I)


def _norm(u):
    return u.strip().rstrip("/").replace("http://", "https://")


def _repo_name(idx, fallback):
    n = (idx.get("repo") or {}).get("name")
    if isinstance(n, dict):
        n = n.get("en-US") or next(iter(n.values()), "")
    return (n or fallback)[:40]


def discover_repos(known):
    """İnternetteki diğer F-Droid depoları: F-Droid'in repo-monitor raporu + IzzyOnDroid'in depo listesi.
    Aynalar (aynı deponun kopyaları), test/nightly depoları ve açılmayanlar atlanır. {etiket: (ad, adres)}."""
    urls = set()
    try:
        rep = json.loads(http_get("https://fdroid.gitlab.io/repo-monitor/report.json", 120, 2))
        urls |= set(rep[max(rep)])
    except Exception as e:                         # noqa: BLE001
        print("[depo] repo-monitor alınamadı:", e, file=sys.stderr)
    try:
        page = http_get("https://android.izzysoft.de/articles/named/list-of-fdroid-repos?lang=en", 120, 2)
        urls |= set(re.findall(r"https://[^\"'<> ]+", page.decode("utf-8", "replace")))
    except Exception as e:                         # noqa: BLE001
        print("[depo] Izzy listesi alınamadı:", e, file=sys.stderr)
    known_n = {_norm(u) for u in known}
    out = []
    for u in sorted({_norm(x) for x in urls}):
        if u in known_n or SKIP_URL.search(u) or "izzysoft.de/articles" in u or "f-droid.org/" in u and "/repo" not in u:
            continue
        if not re.search(r"fdroid|f-droid|/repo$", u, re.I):
            continue
        tag = re.sub(r"[^a-z0-9]+", "-", re.sub(r"^https://", "", u).lower()).strip("-")[:48]
        out.append((tag, u))
    return out


def _fetch_all():
    """Depoları paralel indirir: {etiket: index}. İndirilemeyen depo atlanır (sebebi yazılır).
    Sabit listeye ek olarak bulunan depolar REPOS'a eklenir (öncelik 2)."""
    out = {}
    extra = discover_repos([r[2] for r in REPOS])

    def one(r):
        tag, _, base, _ = r
        try:
            return tag, load_index(tag, base)
        except Exception as e:                     # noqa: BLE001
            print(f"[{tag}] HATA: {str(e)[:120]}", file=sys.stderr, flush=True)
            return tag, None
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for tag, idx in pool.map(one, REPOS):
            if idx is not None:
                out[tag] = idx
    # Aynaları tanımak için: bilinen depoların kendi adresleri ve bildirdikleri ayna adresleri
    seen = {_norm(r[2]) for r in REPOS}
    for idx in out.values():
        repo = idx.get("repo") or {}
        if repo.get("address"):
            seen.add(_norm(repo["address"]))
        for m in repo.get("mirrors") or []:
            if isinstance(m, dict) and m.get("url"):
                seen.add(_norm(m["url"]))
    extra = [(t, u) for t, u in extra if u not in seen]
    print(f"[depo] {len(extra)} ek depo deneniyor", flush=True)

    def probe(x):
        tag, u = x
        try:
            idx = load_index(tag, u, 90)
            return tag, u, idx if idx.get("packages") else None
        except Exception:                          # noqa: BLE001
            return tag, u, None
    added = 0
    with cf.ThreadPoolExecutor(max_workers=12) as pool:
        for tag, u, idx in pool.map(probe, extra):
            if idx is None:
                continue
            addr = _norm((idx.get("repo") or {}).get("address") or u)
            if addr != u and addr in seen:
                continue                            # başka bir deponun aynası
            seen.add(addr)
            seen.add(u)
            REPOS.append((tag, _repo_name(idx, tag), u, 2))
            TIER[tag] = 2
            out[tag] = idx
            added += 1
    print(f"[depo] {added} ek depo eklendi (toplam {len(out)})", flush=True)
    return out


def _int(x, default=0):
    try:
        return int(x) if x not in (None, "") else default
    except (TypeError, ValueError):
        return default


def collect():
    """{paket: {"meta": {...}, "groups": [{"key", "tier", "repos", "variants"}]}}.

    Bir paketin sürümleri imza anahtarına göre gruplanır: aynı anahtarlı sürümler (farklı depolardan da olsa)
    birbirinin üzerine kurulabilir, o yüzden tek grupta birleşir. Farklı anahtarlı grup ayrı kalır.
    """
    indexes = _fetch_all()
    info = {r[0]: r for r in REPOS}
    pkgs = {}
    for tag, _, base, tier in REPOS:
        idx = indexes.get(tag)
        if idx is None:
            continue
        packages = idx.get("packages", {})
        print(f"[{tag}] {len(packages)} paket", flush=True)
        for pname, p in packages.items():
            if tag in SUPPLEMENT and pname not in pkgs:
                continue
            meta = p.get("metadata") or {}
            entry = pkgs.setdefault(pname, {"groups": {}, "metas": []})
            for v in (p.get("versions") or {}).values():
                man = v.get("manifest") or {}
                sdk = man.get("usesSdk") or {}
                fname = (v.get("file") or {}).get("name")
                if not fname:
                    continue
                sg = sorted(s.lower() for s in ((man.get("signer") or {}).get("sha256") or []))
                key = tuple(sg)
                g = entry["groups"].setdefault(key, {"key": key, "tier": tier, "repos": [], "variants": {}})
                g["tier"] = min(g["tier"], tier)
                if tag not in g["repos"]:
                    g["repos"].append(tag)
                url = base + fname if fname.startswith("/") else base + "/" + fname
                g["variants"].setdefault(url, {
                    "u": url, "r": tag,
                    "v": _int(man.get("versionCode")),
                    "vn": str(man.get("versionName") or "")[:24],
                    "m": _int(sdk.get("minSdkVersion"), 1),
                    "x": _int(man.get("maxSdkVersion")),
                    "ts": _int(sdk.get("targetSdkVersion")) or _int(sdk.get("minSdkVersion"), 1),
                    "sz": _int((v.get("file") or {}).get("size")),
                    "ab": [a for a in (man.get("nativecode") or []) if isinstance(a, str)],
                    "tv": 1 if any((f or {}).get("name") == "android.software.leanback"
                                   for f in (man.get("features") or [])) else 0,
                })
            if tag not in SUPPLEMENT and meta:
                entry["metas"].append((tier, tag, base, meta))

    # GitHub Releases: aynı anahtarla imzalı sürümler F-Droid/geliştirici deposu grubuna katılır (daha yeni sürüm gelir).
    if not os.environ.get("NO_GITHUB"):
        try:
            import github_catalog
            gh = github_catalog.collect()
        except Exception as e:                     # noqa: BLE001
            print("[github] HATA:", e, file=sys.stderr)
            gh = {}
        TIER["gh"] = 1
        for pname, g in gh.items():
            entry = pkgs.setdefault(pname, {"groups": {}, "metas": []})
            for v in g["variants"]:
                key = tuple(sorted(s.lower() for s in v["sg"]))
                grp = entry["groups"].setdefault(key, {"key": key, "tier": g["tier"], "repos": [], "variants": {}})
                grp["tier"] = min(grp["tier"], g["tier"])
                if "gh" not in grp["repos"]:
                    grp["repos"].append("gh")
                grp["variants"].setdefault(v["u"], {k: x for k, x in v.items() if k != "sg"})
            m = g["meta"]
            meta = {"name": {"en-US": m["name"]}, "summary": {"en-US": m["summary"]},
                    "description": {"en-US": m["desc"]}, "license": m["license"]}
            if m["icon"]:
                meta["icon"] = {"en-US": {"name": m["icon"]}}
            entry["metas"].append((g["tier"] + 0.5, "gh", "", meta))   # açıklamada depo metni önce gelir
            GH_REPO[pname] = g["repo"]

    best = {}
    for pname, e in pkgs.items():
        groups = []
        for g in e["groups"].values():
            g["variants"] = split_tv(list(g["variants"].values()))
            if g["variants"]:
                g["top"] = max(x["v"] for x in g["variants"])
                groups.append(g)
        if not groups or not e["metas"]:
            continue
        # Açıklama: Türkçe metni olan depo, yoksa en öncelikli depo.
        def has_tr(m):
            return any((m[3].get(f) or {}).get(t) for f in ("summary", "description") for t in ("tr", "tr-TR"))
        e["metas"].sort(key=lambda m: (0 if has_tr(m) else 1, m[0]))
        _, mtag, base, meta = e["metas"][0]
        name, _ = pick_loc(meta.get("name"))
        summary, _ = pick_loc(meta.get("summary"))
        desc, _ = pick_loc(meta.get("description"))
        shots, icon, fg = [], "", ""
        for _, _, b, m in e["metas"]:          # görseller: ilk dolu olan depodan
            shots = shots or screenshots_for(b, m)
            icon = icon or icon_url(b, m)
            fg = fg or feature_graphic(b, m)
        cats = []
        for _, _, _, m in e["metas"]:
            cats = cats or (m.get("categories") or [])[:4]
        best[pname] = {
            "p": pname,
            "groups": groups,
            "n": strip_html(name)[:90] or pname,
            "s": strip_html(summary)[:220],
            "d": strip_html(desc)[:DESC_LIMIT],
            "n_tr": (meta.get("name") or {}).get("tr") or (meta.get("name") or {}).get("tr-TR"),
            "s_tr": (meta.get("summary") or {}).get("tr") or (meta.get("summary") or {}).get("tr-TR"),
            "d_tr": (meta.get("description") or {}).get("tr") or (meta.get("description") or {}).get("tr-TR"),
            "c": cats,
            "l": meta.get("license") or "",
            "i": icon,
            "sc": shots,
            "fg": fg,
        }
    return best


def choose(variants, flavor):
    """Bu sürümün cihaz tiplerinin her biri için en yüksek uygun sürüm; birleşim, yeniden eskiye."""
    chosen = {}
    for sdk in SDKS[flavor]:
        for abis in ABI_PROFILES:
            ok = [v for v in variants if fits(v, sdk, abis)]
            if ok:
                b = max(ok, key=lambda v: (v["v"], -len(v["ab"]) if v["ab"] else 0, -TIER.get(v["r"], 9)))
                chosen[b["u"]] = b
    return sorted(chosen.values(), key=lambda v: -v["v"])


def vjson(vs):
    out = []
    for v in vs:
        o = {"u": v["u"], "v": v["v"], "vn": v["vn"], "m": v["m"], "ts": v["ts"], "sz": v["sz"]}
        if v["x"]:
            o["x"] = v["x"]
        if v["ab"]:
            o["ab"] = v["ab"]
        out.append(o)
    return out


TV_PKG = re.compile(r"(?:^|[._])(?:tv|androidtv|atv|leanback)(?:$|[._])")
TV_NAME = re.compile(r"(?:TV|\bTv)\b|Android ?TV|\bLeanback\b")


WEAR_FILE = re.compile(r"(?:^|[-_.])(?:wear|watch|wearos|automotive|car)(?:[-_.]|$)", re.I)
TV_FILE = re.compile(r"(?:^|[-_.])(?:tv|androidtv|leanback)(?:[-_.]|$)", re.I)


def _file(v):
    return v["u"].rsplit("/", 1)[-1]


def tv_variant(v):
    return bool(v.get("tv") or (v.get("lb") and TV_FILE.search(_file(v))))


def split_tv(variants):
    """Aynı paketle telefon + TV + saat APK'sı yayınlayan projeler (ör. Pocket Casts): saat APK'ları atılır,
    telefon APK'sı varken TV APK'sı da atılır (yoksa telefona TV/saat sürümü seçilebilirdi)."""
    vs = [v for v in variants if not WEAR_FILE.search(_file(v))]
    phone = [v for v in vs if not tv_variant(v)]
    return phone if phone else vs


def tv_app(it, variants):
    """Android TV için yapılmış uygulama mı. Zorunlu leanback ya da yalnız TV başlatıcısı kesin işarettir;
    TV başlatıcısı da olan (VLC gibi ikisinde de çalışan) uygulamalar ancak adı/paketi TV diyorsa TV sayılır."""
    if variants and all(tv_variant(v) for v in variants):
        return True
    named = bool(TV_PKG.search(it["p"].lower()) or TV_NAME.search(it["n"] or ""))
    return bool(variants) and named and all(v.get("lb") for v in variants)


def main():
    data = collect()
    names = {r[0]: r[1] for r in REPOS}

    def rname(tag, pkg):
        return "GitHub · " + GH_REPO.get(pkg, "") if tag == "gh" else names.get(tag, "")
    print(f"[veri] {len(data)} paket")
    # tür → paket → [(grup, seçilen sürümler)], birincil önce: önce depo önceliği, sonra en yeni sürüm
    per = {f: {} for f in SDKS}
    for it in data.values():
        for f in SDKS:
            gs = [(g, choose(g["variants"], f)) for g in it["groups"]]
            gs = [x for x in gs if x[1]]
            if gs:
                gs.sort(key=lambda x: (x[0]["tier"], -x[1][0]["v"]))
                per[f][it["p"]] = gs
    for f in SDKS:
        print(f"[{f}] {len(per[f])} uyumlu paket, "
              f"{sum(1 for x in per[f].values() if len(x) > 1)} tanesinde başka imzalı sürüm de var")
    used = set().union(*[set(x) for x in per.values()])

    jobs = []
    for p in used:
        it = data[p]
        if not it["s_tr"] and it["s"]:
            jobs.append((it["s"], "auto"))
        if not it["d_tr"] and it["d"]:
            jobs.append((it["d"], "auto"))
        if not it["n_tr"] and it["n"] and not re.match(r"^[\w .:+&()/-]+$", it["n"]):
            jobs.append((it["n"], "auto"))
    tr = ensure_translations(jobs)

    stamp = int(time.time())
    dist = os.environ.get("DIST")
    meta_all = {"t": stamp, "flavors": {}}
    tv_tr = {}
    for f, groups in per.items():
        out = []
        for p, gs in groups.items():
            it = data[p]
            name = it["n_tr"] or it["n"]
            summary = strip_html(it["s_tr"] or "") or tr.get(it["s"], "") or it["s"]
            # Telefon/tablet: uzun açıklama özgün dilinde (uygulama içinde "Türkçeye çevir" ile çevrilir).
            # TV için hazır çeviri ayrı dosyada (catalog-tr.json.gz): uygulama TV kipinde onu kullanır.
            native_d = strip_html(it["d_tr"] or "")
            desc = native_d or it["d"]
            if not native_d and tr.get(it["d"]):
                tv_tr[it["p"]] = {"h": hashlib.sha1(desc.encode("utf-8")).hexdigest()[:10], "d": tr[it["d"]]}
            g0, vs0 = gs[0]
            o = {
                "p": it["p"], "n": name, "s": summary, "d": desc,
                "c": it["c"], "l": it["l"], "i": it["i"], "r": vs0[0]["r"], "rn": rname(vs0[0]["r"], it["p"]),
                "sc": it["sc"], "fg": it["fg"],
                "t": 1 if (it["s_tr"] or it["d_tr"]) else 0, "vs": vjson(vs0), "sg": list(g0["key"]),
            }
            if tv_app(it, vs0):
                o["tv"] = 1                         # yalnızca TV'de anlamlı: telefon/tablette listelenmez
            alts = [{"r": vs[0]["r"], "rn": rname(vs[0]["r"], it["p"]), "sg": list(g["key"]), "vs": vjson(vs)}
                    for g, vs in gs[1:] if g["key"]]
            if alts:
                o["alt"] = alts
            out.append(o)
        out.sort(key=lambda x: x["n"].lower())
        body = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        nalt = sum(1 for x in out if "alt" in x)
        if not os.environ.get("NO_ASSETS"):
            dest = OUTS[f]
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            open(dest, "wb").write(body)
            with open(os.path.join(os.path.dirname(dest), "catalog-meta.json"), "w") as fh:
                json.dump({"t": stamp}, fh)
            print(f"[yazıldı] {dest}")
        if dist:
            import gzip
            os.makedirs(dist, exist_ok=True)
            gz = gzip.compress(body, 9, mtime=0)
            open(os.path.join(dist, f"catalog-{f}.json.gz"), "wb").write(gz)
            meta_all["flavors"][f] = {"sha256": hashlib.sha256(gz).hexdigest(), "size": len(gz), "n": len(out)}
        print(f"  [{f}] {len(out)} uygulama · {sum(len(x['vs']) for x in out)} APK · {nalt} başka imzalı · "
              f"{sum(1 for x in out if x['sc'])} ekran görüntülü · {len(body)/1024:.0f} KB")
    if dist:
        import gzip
        gz = gzip.compress(json.dumps(tv_tr, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9, mtime=0)
        open(os.path.join(dist, "catalog-tr.json.gz"), "wb").write(gz)
        meta_all["tr"] = {"sha256": hashlib.sha256(gz).hexdigest(), "size": len(gz), "n": len(tv_tr)}
        with open(os.path.join(dist, "catalog-meta.json"), "w") as fh:
            json.dump(meta_all, fh)
        print(f"[dist] {dist}: {json.dumps(meta_all)}")


if __name__ == "__main__":
    main()
