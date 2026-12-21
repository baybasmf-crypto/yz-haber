# yz-haber toplayici: kaynaklardan haberleri ceker, puanlar, Turkce ozetler ve data/news.json dosyasina yazar.
import json, os, re, html, difflib, urllib.request, urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

GUN_SAKLA = 30          # arsivde kac gun tutulsun
OZET_SAYISI = 40        # gunde en fazla kac habere yapay zeka ozeti yazilsin
KATEGORILER = ["Yeni modeller", "Şirket ve iş dünyası", "Araştırma",
               "Araçlar ve uygulamalar", "Düzenleme ve etik", "Donanım"]
API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")
SIMDI = datetime.now(timezone.utc)


def indir(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (yz-haber RSS okuyucu)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def temizle(metin, uzunluk=500):
    metin = html.unescape(re.sub(r"<[^>]+>", " ", metin or ""))
    metin = re.sub(r"\s+", " ", metin).strip()
    return metin[:uzunluk]


def tarih_oku(deger):
    if not deger:
        return None
    deger = deger.strip()
    try:
        d = parsedate_to_datetime(deger)
    except Exception:
        try:
            d = datetime.fromisoformat(deger.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def etiket(el):
    return el.tag.split("}")[-1]


def cocuk_metin(el, *adlar):
    for c in el:
        if etiket(c) in adlar and (c.text or "").strip():
            return c.text
    return ""


def besleme_coz(veri):
    kok = ET.fromstring(veri)
    haberler = []
    for el in kok.iter():
        ad = etiket(el)
        if ad not in ("item", "entry"):
            continue
        baslik = temizle(cocuk_metin(el, "title"), 300)
        link = ""
        for c in el:
            if etiket(c) == "link":
                link = c.get("href") or (c.text or "")
                if c.get("rel") in (None, "alternate") and link:
                    break
        aciklama = cocuk_metin(el, "description", "summary", "content", "encoded")
        tarih = tarih_oku(cocuk_metin(el, "pubDate", "published", "updated", "date"))
        if baslik and link:
            haberler.append({"title": baslik, "link": link.strip(),
                             "desc": aciklama or "", "date": tarih})
    return haberler


def anahtar(baslik):
    return re.sub(r"[^a-z0-9ğüşöçı ]", "", baslik.lower())


def gemini(haberler):
    """Haberlere Turkce ozet, kategori ve onem puani yazdirir. Hata olursa bos sozluk dondurur."""
    if not API_KEY or not haberler:
        return {}
    liste = "\n".join(f'{i}. Başlık: {h["title"]}\n   Metin: {temizle(h["desc"], 600)}'
                      for i, h in enumerate(haberler))
    istem = (
        "Aşağıdaki yapay zekâ ve teknoloji haberlerinin her biri için JSON üret.\n"
        "Kurallar: 'ozet' 2-3 cümlelik Türkçe özet olsun ve yalnızca verilen başlık ve metne dayansın, "
        "yorum ya da tahmin ekleme. 'kategori' şunlardan biri olsun: " + ", ".join(KATEGORILER) + ". "
        "'onem' 1-5 arası tam sayı olsun: 5 sektörü etkileyen büyük gelişme, 1 küçük ya da niş haber.\n"
        "Sadece şu biçimde bir JSON listesi döndür: "
        '[{"id": 0, "ozet": "...", "kategori": "...", "onem": 3}]\n\n' + liste)
    govde = json.dumps({"contents": [{"parts": [{"text": istem}]}],
                        "generationConfig": {"responseMimeType": "application/json"}}).encode()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    req = urllib.request.Request(url, data=govde, headers={
        "Content-Type": "application/json", "x-goog-api-key": API_KEY})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            cevap = json.load(r)
        metin = cevap["candidates"][0]["content"]["parts"][0]["text"]
        sonuc = {}
        for s in json.loads(metin):
            sonuc[int(s["id"])] = s
        return sonuc
    except Exception as e:
        print(f"UYARI: Gemini özeti alınamadı ({e}). Kaynağın kendi özeti kullanılacak.")
        return {}


def kural_kategori(baslik):
    b = baslik.lower()
    kurallar = [
        ("Donanım", ["chip", "gpu", "nvidia", "tpu", "semiconductor", "çip", "data center", "veri merkezi"]),
        ("Düzenleme ve etik", ["law", "regulat", "ban", "lawsuit", "court", "safety", "copyright", "eu ", "yasa", "dava"]),
        ("Yeni modeller", ["gpt", "gemini", "claude", "llama", "model", "release", "launch"]),
        ("Şirket ve iş dünyası", ["funding", "raises", "acquir", "ipo", "valuation", "yatırım", "satın", "ceo"]),
        ("Araştırma", ["paper", "research", "study", "arxiv", "araştırma"]),
    ]
    for kat, kelimeler in kurallar:
        if any(k in b for k in kelimeler):
            return kat
    return "Araçlar ve uygulamalar"


def main():
    os.makedirs("data", exist_ok=True)
    kaynaklar = json.load(open("sources.json", encoding="utf-8"))["sources"]
    eski = []
    if os.path.exists("data/news.json"):
        eski = json.load(open("data/news.json", encoding="utf-8")).get("items", [])
    bilinen = {h["link"] for h in eski}
    for h in eski:
        for k in h.get("sources", []):
            bilinen.add(k["link"])

    yeni, durum = [], []
    sinir = SIMDI - timedelta(days=2)
    for k in kaynaklar:
        try:
            haberler = besleme_coz(indir(k["url"]))
            say = 0
            for h in haberler:
                if h["date"] and h["date"] < sinir:
                    continue
                if h["link"] in bilinen or say >= k.get("max", 10):
                    continue
                puan = re.search(r"Points:\s*(\d+)", h["desc"])
                h.update(source=k["name"], type=k["type"], weight=k.get("weight", 1),
                         points=int(puan.group(1)) if puan else 0)
                yeni.append(h)
                say += 1
            durum.append({"name": k["name"], "ok": True, "count": say})
            print(f"ÇALIŞIYOR  {k['name']}: {say} yeni haber")
        except Exception as e:
            durum.append({"name": k["name"], "ok": False, "error": str(e)[:200]})
            print(f"HATA       {k['name']}: {e}")

    # Ayni haberi tek kartta birlestir
    gruplar = []
    for h in yeni:
        for g in gruplar:
            if difflib.SequenceMatcher(None, anahtar(h["title"]), anahtar(g[0]["title"])).ratio() > 0.75:
                g.append(h)
                break
        else:
            gruplar.append([h])

    kartlar = []
    for g in gruplar:
        g.sort(key=lambda x: (x["type"] != "Resmi duyuru", -x["weight"]))
        ana = g[0]
        kaynak_adlari = {x["source"] for x in g}
        puan = max(x["weight"] for x in g) + 2 * (len(kaynak_adlari) - 1)
        puan += min(max(x["points"] for x in g) / 200, 3)
        kartlar.append({"title": ana["title"], "link": ana["link"], "desc": ana["desc"],
                        "type": ana["type"], "score": round(puan, 2),
                        "date": (ana["date"] or SIMDI).isoformat(),
                        "sources": [{"name": x["source"], "link": x["link"]} for x in g]})

    # En yuksek puanlilara yapay zeka ozeti; 20'lik gruplar halinde
    kartlar.sort(key=lambda x: -x["score"])
    ozetlenecek = kartlar[:OZET_SAYISI]
    for i in range(0, len(ozetlenecek), 20):
        parca = ozetlenecek[i:i + 20]
        sonuc = gemini(parca)
        for j, kart in enumerate(parca):
            s = sonuc.get(j)
            if s:
                kart["summary"] = s.get("ozet", "")
                kart["category"] = s.get("kategori") if s.get("kategori") in KATEGORILER else kural_kategori(kart["title"])
                kart["score"] = round(kart["score"] + 1.5 * int(s.get("onem", 3)), 2)
                kart["ai"] = True
    for kart in kartlar:
        kart.setdefault("summary", temizle(kart["desc"], 300))
        kart.setdefault("category", kural_kategori(kart["title"]))
        kart.setdefault("ai", False)
        kart["collected"] = SIMDI.strftime("%Y-%m-%d")
        kart.pop("desc", None)

    hepsi = kartlar + eski
    kesim = (SIMDI - timedelta(days=GUN_SAKLA)).strftime("%Y-%m-%d")
    hepsi = [h for h in hepsi if h["collected"] >= kesim]
    hepsi.sort(key=lambda x: (x["collected"], x["score"]), reverse=True)

    json.dump({"updated": SIMDI.isoformat(), "items": hepsi},
              open("data/news.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump({"updated": SIMDI.isoformat(), "sources": durum},
              open("data/status.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"Bitti: {len(kartlar)} yeni kart, arşivde toplam {len(hepsi)} haber.")


if __name__ == "__main__":
    main()
