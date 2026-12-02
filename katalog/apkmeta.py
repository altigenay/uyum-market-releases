#!/usr/bin/env python3
"""
Uzaktaki bir APK'nın kimliğini dosyanın tamamını indirmeden okur (HTTP Range ile ~50-200 KB):
paket adı, versionCode, versionName, minSdk, targetSdk, işlemci türleri (lib/<abi>/) ve imza sertifikasının
SHA-256'sı (APK Signature Scheme v2/v3 bloğundan; F-Droid'in "signer" alanıyla ve Android'in imza denetimiyle aynı).

    python3 apkmeta.py <apk adresi>
"""
import json
import struct
import subprocess
import sys
import zlib
import hashlib

UA = "Mozilla/5.0 (X11; Linux x86_64) UyumMarketCatalog/5.0"
CURL = "/usr/bin/curl"

ATTR_IDS = {
    0x0101021B: "versionCode",
    0x0101021C: "versionName",
    0x0101020C: "minSdkVersion",
    0x01010270: "targetSdkVersion",
    0x01010271: "maxSdkVersion",
}


class Remote:
    """Range istekleriyle okunan uzak dosya (yönlendirmeler izlenir)."""

    def __init__(self, url, size=0):
        self.url = url
        self.size = size or self._size()

    def _curl(self, args):
        r = subprocess.run([CURL, "-sL", "--fail", "--max-time", "60", "-A", UA] + args + [self.url],
                           capture_output=True)
        if r.returncode != 0:
            raise IOError("curl rc=%d" % r.returncode)
        return r.stdout

    def _size(self):
        head = self._curl(["-r", "0-0", "-D", "-", "-o", "/dev/null"]).decode("latin-1")
        size = 0
        for line in head.splitlines():
            if line.lower().startswith("content-range:") and "/" in line:
                size = int(line.rsplit("/", 1)[1].strip())
        if not size:
            raise IOError("boyut alınamadı (Range desteklenmiyor olabilir)")
        return size

    def read(self, off, n):
        if n <= 0:
            return b""
        data = self._curl(["-r", "%d-%d" % (off, off + n - 1)])
        if len(data) != n:
            raise IOError("eksik okuma %d/%d" % (len(data), n))
        return data


def _central_directory(f):
    tail_len = min(f.size, 65557)
    tail = f.read(f.size - tail_len, tail_len)
    i = tail.rfind(b"PK\x05\x06")
    if i < 0:
        raise ValueError("ZIP sonu bulunamadı")
    _, _, _, _, count, cd_size, cd_off, _ = struct.unpack("<IHHHHIIH", tail[i:i + 22])
    cd = f.read(cd_off, cd_size)
    entries = {}
    p = 0
    for _ in range(count):
        if cd[p:p + 4] != b"PK\x01\x02":
            break
        (method, _, _, _, csize, usize, nlen, xlen, clen, _, _, _, loff) = struct.unpack(
            "<HHHIIIHHHHHII", cd[p + 10:p + 46])
        name = cd[p + 46:p + 46 + nlen].decode("utf-8", "replace")
        entries[name] = (method, csize, usize, loff)
        p += 46 + nlen + xlen + clen
    return entries, cd_off


def _entry(f, e):
    method, csize, usize, loff = e
    head = f.read(loff, 30)
    nlen, xlen = struct.unpack("<HH", head[26:30])
    data = f.read(loff + 30 + nlen + xlen, csize)
    return zlib.decompress(data, -15) if method == 8 else data


def _strings(buf, off):
    """ResStringPool → liste."""
    _, hsize, _ = struct.unpack("<HHI", buf[off:off + 8])
    count, _, flags, s_start, _ = struct.unpack("<IIIII", buf[off + 8:off + 28])
    utf8 = flags & 0x100
    offs = struct.unpack("<%dI" % count, buf[off + hsize:off + hsize + 4 * count])
    base = off + s_start
    out = []
    for o in offs:
        p = base + o
        if utf8:
            n = buf[p]
            p += 2 if n & 0x80 else 1
            n = buf[p]
            if n & 0x80:
                n = ((n & 0x7F) << 8) | buf[p + 1]
                p += 2
            else:
                p += 1
            out.append(buf[p:p + n].decode("utf-8", "replace"))
        else:
            n = struct.unpack("<H", buf[p:p + 2])[0]
            p += 2
            if n & 0x8000:
                n = ((n & 0x7FFF) << 16) | struct.unpack("<H", buf[p:p + 2])[0]
                p += 2
            out.append(buf[p:p + 2 * n].decode("utf-16-le", "replace"))
    return out


def parse_manifest(buf):
    """İkili AndroidManifest.xml → {package, versionCode, versionName, minSdkVersion, targetSdkVersion}."""
    out = {}
    strings, resmap = [], []
    p = 8
    while p < len(buf):
        ctype, hsize, csize = struct.unpack("<HHI", buf[p:p + 8])
        if csize <= 0:
            break
        if ctype == 0x0001:
            strings = _strings(buf, p)
        elif ctype == 0x0180:
            n = (csize - hsize) // 4
            resmap = list(struct.unpack("<%dI" % n, buf[p + hsize:p + hsize + 4 * n]))
        elif ctype == 0x0102:                       # başlangıç etiketi
            name_i = struct.unpack("<I", buf[p + 20:p + 24])[0]
            tag = strings[name_i] if name_i < len(strings) else ""
            a_start, a_size, a_count = struct.unpack("<HHH", buf[p + 24:p + 30])
            q = p + 16 + a_start
            if tag in ("uses-feature", "category"):    # TV'ye özgü mü: leanback zorunlu ya da yalnız TV başlatıcısı
                attrs = {}
                for _ in range(a_count):
                    _, aname, raw, _, _, dtype, data = struct.unpack("<IIIHBBI", buf[q:q + 20])
                    rid = resmap[aname] if aname < len(resmap) else 0
                    if rid == 0x01010003 and dtype == 0x03 and data < len(strings):
                        attrs["name"] = strings[data]
                    elif rid == 0x0101028E and dtype == 0x12:
                        attrs["required"] = data != 0
                    q += a_size
                if tag == "uses-feature" and attrs.get("name"):
                    out.setdefault("_features", {})[attrs["name"]] = attrs.get("required", True)
                elif tag == "category" and attrs.get("name"):
                    out.setdefault("_categories", set()).add(attrs["name"])
            if tag in ("manifest", "uses-sdk"):
                for _ in range(a_count):
                    _, aname, raw, _, _, dtype, data = struct.unpack("<IIIHBBI", buf[q:q + 20])
                    key = ATTR_IDS.get(resmap[aname]) if aname < len(resmap) else None
                    if key is None and aname < len(strings):
                        key = strings[aname] if strings[aname] in ("package",) + tuple(ATTR_IDS.values()) else None
                    if key:
                        if dtype == 0x03:           # dize
                            val = strings[data] if data < len(strings) else ""
                        elif dtype in (0x10, 0x11):  # tamsayı
                            val = data
                        elif raw != 0xFFFFFFFF and raw < len(strings):
                            val = strings[raw]
                        else:
                            val = None              # kaynak başvurusu (@string/...): çözülemez
                        if val is not None and key not in out:
                            out[key] = val
                    q += a_size
        p += csize
    return out


def _signer(f, cd_off):
    """APK Signing Block'taki ilk imzalayanın sertifikasının SHA-256'sı (v3 öncelikli, sonra v2)."""
    if cd_off < 32:
        return None
    foot = f.read(cd_off - 24, 24)
    if foot[8:] != b"APK Sig Block 42":
        return None
    size = struct.unpack("<Q", foot[:8])[0]
    blk = f.read(cd_off - size - 8, size + 8)
    pairs = {}
    p = 8
    end = len(blk) - 24
    while p < end:
        ln, pid = struct.unpack("<QI", blk[p:p + 12])
        pairs[pid] = blk[p + 12:p + 8 + ln]
        p += 8 + ln
    for pid in (0xF05368C0, 0x7109871A):
        v = pairs.get(pid)
        if not v:
            continue
        try:
            def lp(b, i):
                n = struct.unpack("<I", b[i:i + 4])[0]
                return b[i + 4:i + 4 + n], i + 4 + n
            signers, _ = lp(v, 0)
            signer, _ = lp(signers, 0)
            signed, _ = lp(signer, 0)
            _, i = lp(signed, 0)                    # digests
            certs, _ = lp(signed, i)
            cert, _ = lp(certs, 0)
            return hashlib.sha256(cert).hexdigest()
        except Exception:                           # noqa: BLE001
            continue
    return None


def inspect(url, size=0):
    f = Remote(url, size)
    entries, cd_off = _central_directory(f)
    if "AndroidManifest.xml" not in entries:
        raise ValueError("APK değil (AndroidManifest.xml yok)")
    m = parse_manifest(_entry(f, entries["AndroidManifest.xml"]))
    abis = sorted({n.split("/")[1] for n in entries if n.startswith("lib/") and n.count("/") >= 2})
    return {
        "p": m.get("package", ""),
        "v": int(m.get("versionCode") or 0),
        "vn": str(m.get("versionName") or "")[:24],
        "m": int(m.get("minSdkVersion") or 1) if str(m.get("minSdkVersion", "1")).isdigit() else 1,
        "ts": int(m.get("targetSdkVersion") or 0) if str(m.get("targetSdkVersion", "0")).isdigit() else 0,
        "x": int(m.get("maxSdkVersion") or 0) if str(m.get("maxSdkVersion", "0")).isdigit() else 0,
        "ab": abis,
        "sg": _signer(f, cd_off),
        "sz": f.size,
        "tv": 1 if tv_only(m) else 0,
        "lb": 1 if "android.intent.category.LEANBACK_LAUNCHER" in (m.get("_categories") or set()) else 0,
    }


def tv_only(m):
    """Yalnızca Android TV'de çalışan uygulama: leanback özelliği zorunlu, ya da TV başlatıcısı var ama
    telefon/tablet başlatıcısı (LAUNCHER) yok."""
    if (m.get("_features") or {}).get("android.software.leanback"):
        return True
    cats = m.get("_categories") or set()
    return "android.intent.category.LEANBACK_LAUNCHER" in cats and "android.intent.category.LAUNCHER" not in cats


if __name__ == "__main__":
    print(json.dumps(inspect(sys.argv[1]), indent=1))
