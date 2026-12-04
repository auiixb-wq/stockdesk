"""รายชื่อหุ้นทั้งตลาด (Yahoo screener) รหัสหุ้นไม่ซ้ำข้ามตลาด ราคาล่าสุดทั้งตลาด (CNBC/Yahoo) และราคาย้อนหลัง 5 ปี"""
import json, re, time, datetime as dt, os
import urllib.request, urllib.parse

import yfinance as yf
from yfinance import EquityQuery
from .common import CFG, DATA, ERRORS, UA, load, num, plain, save, ysym


def uniq_keys(items):
    """ชื่อย่อซ้ำกันระหว่างตลาด (เช่น TEAM = Team Precision กับ Atlassian) ทำให้ราคา กราฟ และงบของสองบริษัทเขียนทับกัน
    ฝั่งหนึ่งใช้ชื่อเดิม (หุ้นไทย หรือหุ้นในรายการหลัก) อีกฝั่งเติม .US/.BK เป็นรหัสในระบบ ส่วนหน้าเว็บแสดงชื่อเดิม"""
    pref = {x["s"]: x["m"] for x in CFG["stocks"]}
    mk = {}
    for i in items:
        mk.setdefault(plain(i["s"]), set()).add(i["m"])
    clash = {p for p, ms in mk.items() if len(ms) > 1}
    for i in items:
        p = plain(i["s"])
        if p in clash:
            i["s"] = p if i["m"] == pref.get(p, "TH") else p + (".US" if i["m"] == "US" else ".BK")
    return clash


def clean_clashes(clash):
    """ครั้งเดียว: ลบไฟล์ราคา/งบเดิมของชื่อย่อที่ซ้ำ เพราะอาจเป็นข้อมูลของอีกบริษัทที่เขียนทับไว้ แล้วให้ดึงใหม่"""
    d0 = os.path.join(DATA, "hist")
    mark = os.path.join(d0, ".keys_v1")
    if not clash or os.path.exists(mark):
        return
    os.makedirs(os.path.join(d0, "fin"), exist_ok=True)
    for p in clash:
        for f in (os.path.join(d0, p + ".json"), os.path.join(d0, "fin", p + ".json")):
            if os.path.exists(f):
                os.remove(f)
    fund = load("fund.json", {})
    if fund:
        save("fund.json", {k: v for k, v in fund.items() if k not in clash})
    open(mark, "w").write(",".join(sorted(clash)))
    open(os.path.join(DATA, ".hist_new"), "w").close()
    ERRORS.append(f"แยกชื่อย่อซ้ำ {len(clash)} ตัว ดึงข้อมูลใหม่")


YSEC = {"Technology": "tech", "Financial Services": "bank", "Energy": "energy", "Healthcare": "health",
        "Consumer Cyclical": "consumer", "Consumer Defensive": "consumer", "Industrials": "industrial",
        "Basic Materials": "materials", "Real Estate": "property", "Utilities": "utility", "Communication Services": "comm"}
US_EX = ["NMS", "NYQ", "NGM", "NCM", "ASE", "BTS", "PCX"]


def base_query(m):
    if m == "TH":
        return EquityQuery("eq", ["exchange", "SET"])
    return EquityQuery("and", [EquityQuery("is-in", ["exchange"] + US_EX),
                               EquityQuery("gt", ["intradaymarketcap", CFG.get("usMinCap", 5e9)])])


def screen(q, limit=3000):
    rows, off = [], 0
    while off < limit:
        r = yf.screen(q, offset=off, size=250, sortField="intradaymarketcap", sortAsc=False)
        qs = r.get("quotes", [])
        rows += qs
        if len(qs) < 250:
            break
        off += 250
        time.sleep(0.3)
    return rows


def keep(x, m):
    sym = x.get("symbol", "")
    if x.get("quoteType") != "EQUITY":
        return False
    if m == "TH":  # หุ้นสามัญเท่านั้น: ไม่เอา NVDR (-R), หุ้นต่างประเทศ (-F), warrant (-W) และ DR
        name = (x.get("shortName") or "") + " " + (x.get("longName") or "")
        return bool(re.fullmatch(r"[A-Z0-9&]+\.BK", sym)) and not re.search(r"_DR|#|\bDR\b", name)
    if re.search(r"-P[A-Z]*$", sym):  # หุ้นบุริมสิทธิ์ (เช่น JPM-PC) ไม่ใช่หุ้นสามัญ
        return False
    return "." not in sym or sym.count("-") == 1


def disp(sym, m):
    return sym[:-3] if m == "TH" and sym.endswith(".BK") else sym


def quote_of(x):
    p, prev = num(x.get("regularMarketPrice")), num(x.get("regularMarketPreviousClose"))
    return {"p": p, "prev": prev, "chg": num(x.get("regularMarketChangePercent"), 3), "ts": x.get("regularMarketTime"),
            "v": x.get("regularMarketVolume"), "o": num(x.get("regularMarketOpen")), "h": num(x.get("regularMarketDayHigh")),
            "l": num(x.get("regularMarketDayLow"))}


def cnbc_th_quotes(uni):
    """ราคาหุ้นไทยจาก CNBC (ล่าช้าราว 15 นาที เร็วกว่า Yahoo ที่ล่าช้าราว 30 นาที) ขอทีละ 40 ตัว"""
    keys = {plain(i["s"]): i["s"] for i in uni["items"] if i["m"] == "TH" and re.fullmatch(r"[A-Z0-9]+", plain(i["s"]))}
    syms = list(keys)
    got = {}

    def one(k):
        part = syms[k:k + 40]
        url = ("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols="
               + urllib.parse.quote("|".join(s + "-TH" for s in part))
               + "&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json")
        for attempt in (1, 2):  # ลองใหม่อีกครั้งถ้าชุดไหนหมดเวลา
            try:
                d = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=25).read())
                rows = d["FormattedQuoteResult"]["FormattedQuote"]
                return rows if isinstance(rows, list) else [rows]
            except Exception as e:
                if attempt == 2:
                    ERRORS.append(f"cnbc TH {k}: {str(e)[:80]}")
        return []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:  # ขอพร้อมกัน 4 ชุด (8 ชุดถูก CNBC หน่วงจนหมดเวลา)
        batches = list(ex.map(one, range(0, len(syms), 40)))
    for rows in batches:
        for q in rows:
            try:
                s = keys.get(str(q["symbol"]).removesuffix("-TH"))
                if not s:  # ชื่อย่อที่ไม่อยู่ในรายชื่อหุ้นไทยของเรา ห้ามใช้ (อาจชนกับหุ้นสหรัฐฯ ชื่อเดียวกัน เช่น FE)
                    continue
                p = float(str(q["last"]).replace(",", ""))
                prev = float(str(q.get("previous_day_closing") or "0").replace(",", "")) or None
                ts = int(dt.datetime.strptime(q["last_time"], "%Y-%m-%dT%H:%M:%S.%f%z").timestamp())
                v = int(str(q.get("volume") or "0").replace(",", "")) or None
                f = lambda k: (lambda z: z if z and z > 0 else None)(float(str(q.get(k) or "0").replace(",", "") or 0))
                if p > 0:
                    got[s] = {"p": p, "prev": prev, "chg": round((p / prev - 1) * 100, 3) if prev else None, "ts": ts, "v": v,
                              "o": f("open"), "h": f("high"), "l": f("low"), "src": "CNBC"}
            except Exception:
                continue
    return got


def keep_old_sectors(items, old_items, failed, seen):
    """กลุ่มที่ดึงจาก Yahoo ไม่สำเร็จ (หมดเวลา/ได้ 0 ตัว) ใช้รายชื่อเดิมของกลุ่มนั้นแทน
    เคยเกิดจริง: กลุ่มการเงินไทยหมดเวลา หุ้นไทยทั้งกลุ่มหายจากระบบ หุ้นสหรัฐฯ ชื่อเดียวกัน (BAM MFC FE BYD) ได้ชื่อเดิมไป
    แล้วชนกับราคาเก่าของหุ้นไทยใน quotes.json"""
    back = 0
    for i in old_items:
        if (i.get("m"), i.get("sec")) in failed and i.get("y") not in seen:
            seen.add(i.get("y"))
            items.append({**i, "s": plain(i["s"])})  # ชื่อที่ไม่ซ้ำ uniq_keys คิดใหม่ทีหลัง
            back += 1
    if back:
        ERRORS.append(f"universe: ใช้รายชื่อเดิม {back} ตัวของกลุ่มที่ดึงไม่สำเร็จ {sorted(failed)}")
    return back


_ST = {}


def settrade_th_quotes(uni, limit=400):
    """ราคาหุ้นไทยแบบเรียลไทม์จาก Settrade Open API (ใช้ key ใน GitHub Secrets ของเจ้าของเว็บ)
    ไม่มี key / เป็น sandbox (ข้อมูลทดสอบ ไม่ใช่ราคาจริง) / ล้ม → คืนค่าว่าง แล้วใช้แหล่งเดิม (CNBC ล่าช้า ~15 นาที)"""
    env = {k: os.environ.get("SETTRADE_" + k, "") for k in ("APP_ID", "APP_SECRET", "APP_CODE", "BROKER_ID")}
    if not all(env.values()) or env["BROKER_ID"].upper() == "SANDBOX" or _ST.get("off"):
        return {}
    try:
        if "mkt" not in _ST:
            from settrade_v2 import Investor
            inv = Investor(app_id=env["APP_ID"], app_secret=env["APP_SECRET"], app_code=env["APP_CODE"], broker_id=env["BROKER_ID"], is_auto_queue=False)
            _ST["mkt"] = inv.MarketData()
        mkt = _ST["mkt"]
    except Exception as e:
        _ST["fail"] = _ST.get("fail", 0) + 1
        if _ST["fail"] >= 3:
            _ST["off"] = 1  # login ไม่ผ่านซ้ำ ๆ: หยุดลองในงานนี้ ไม่ให้ถ่วงรอบราคา
        ERRORS.append(f"settrade login: {type(e).__name__}")
        return {}
    th = sorted([i for i in uni["items"] if i["m"] == "TH" and re.fullmatch(r"[A-Z0-9]+", plain(i["s"]))], key=lambda i: -(i.get("mc") or 0))[:limit]
    now, got, bad = int(time.time()), {}, [0]

    def one(i):
        try:
            d = mkt.get_quote_symbol(plain(i["s"]))
            f = lambda *ks: next((float(d[k]) for k in ks if d.get(k) not in (None, "", 0)), None)
            p, prev = f("last"), f("prior", "previousClose")
            if p and p > 0:
                got[i["s"]] = {"p": p, "prev": prev, "chg": round((p / prev - 1) * 100, 3) if prev else None, "ts": now,
                               "v": int(f("totalVolume", "volume") or 0) or None, "o": f("open", "open1"), "h": f("high"), "l": f("low"), "src": "SET"}
        except Exception:
            bad[0] += 1
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(one, th))
    if bad[0]:
        ERRORS.append(f"settrade quote: ล้ม {bad[0]} ตัว")
    return got


def fetch_universe():
    """รายชื่อหุ้นทั้งตลาดพร้อมกลุ่มอุตสาหกรรม (วันละครั้ง) แยก query ตาม sector เพื่อได้ sector มาด้วย"""
    old = load("universe.json", {"items": []})
    full = os.environ.get("FULL") == "1" or not old["items"]
    if not full:
        before = [i["s"] for i in old["items"]]
        clean_clashes(uniq_keys(old["items"]))
        if before != [i["s"] for i in old["items"]]:
            save("universe.json", old)
        return old
    items, seen, failed = [], set(), set()
    for m in ("TH", "US"):
        for ysec, sec in YSEC.items():
            n0 = len(items)
            try:
                for x in screen(EquityQuery("and", [base_query(m), EquityQuery("eq", ["sector", ysec])])):
                    if not keep(x, m) or x["symbol"] in seen:
                        continue
                    seen.add(x["symbol"])
                    items.append({"s": disp(x["symbol"], m), "y": x["symbol"], "n": x.get("longName") or x.get("shortName"),
                                  "m": m, "sec": sec, "mc": num(x.get("marketCap"), 0), "pe": num(x.get("trailingPE"), 2),
                                  "dy": num(x.get("dividendYield"), 2), "pb": num(x.get("priceToBook"), 2),
                                  "sh": num(x.get("sharesOutstanding"), 0), "bv": num(x.get("bookValue"), 3),
                                  "eps": num(x.get("epsTrailingTwelveMonths"), 3), "cur": x.get("currency"),
                                  "fcur": x.get("financialCurrency"), "ed": x.get("earningsTimestampStart"), **quote_of(x)})
            except Exception as e:
                ERRORS.append(f"universe {m} {ysec}: {str(e)[:80]}")
                failed.add((m, sec))
            if len(items) - n0 == 0:
                failed.add((m, sec))
    keep_old_sectors(items, old["items"], failed, seen)
    for s in CFG["stocks"]:  # หุ้นในรายการหลักต้องมีเสมอ
        if not any(i["s"] == s["s"] and i["m"] == s["m"] for i in items):
            items.append({"s": s["s"], "y": ysym(s), "n": s["n"], "m": s["m"], "sec": s["sec"]})
    if len(items) < 50 and old["items"]:
        ERRORS.append(f"universe: ได้แค่ {len(items)} ตัว ใช้รายชื่อเดิม")
        return old
    clean_clashes(uniq_keys(items))
    out = {"updated": int(time.time()), "items": items}
    save("universe.json", out)
    return out


def market_quotes(uni, markets=("TH", "US")):
    """ราคาล่าสุดทั้งตลาดในไม่กี่คำขอ (ไม่แยก sector)"""
    want = {i["y"]: i["s"] for i in uni["items"] if i["m"] in markets}
    got = {}
    for m in markets:
        try:
            for x in screen(base_query(m)):
                if x.get("symbol") in want:
                    got[want[x["symbol"]]] = quote_of(x)
        except Exception as e:
            ERRORS.append(f"quotes {m}: {str(e)[:80]}")
    return got


def fetch_hist(uni):
    """ราคาย้อนหลังรายวันของทุกหุ้น เขียนแยกไฟล์ data/hist/<symbol>.json (วันละครั้ง)"""
    d0 = os.path.join(DATA, "hist")
    os.makedirs(d0, exist_ok=True)
    # วันละ 2 รอบ: หลังตลาดไทยปิด (HIST=1) และหลังตลาดสหรัฐฯ ปิด (FULL=1) สัญญาณซื้อคิดจากราคาปิดชุดนี้
    full = os.environ.get("FULL") == "1" or os.environ.get("HIST") == "1" or len(os.listdir(d0)) < len(uni["items"]) * .5
    if not full:
        return
    open(os.path.join(DATA, ".hist_new"), "w").close()  # บอก publish.sh ให้อัปเดต branch hist
    ys = [i["y"] for i in uni["items"]]
    for k in range(0, len(ys), 150):
        chunk = ys[k:k + 150]
        for period in ("5y",):  # 5 ปีทุกตัว: ทดสอบย้อนหลังได้ทั้งช่วงขาขึ้นและขาลง
            part = chunk
            if not part:
                continue
            try:
                df = yf.download(part, period=period, interval="1d", group_by="ticker", auto_adjust=False, threads=True, progress=False)
            except Exception as e:
                ERRORS.append(f"hist chunk {k}: {str(e)[:80]}")
                continue
            for y in part:
                try:
                    d = (df[y] if len(part) > 1 else df).dropna(subset=["Close"]).copy()
                    # แท่งล่าสุดบางวัน Yahoo ส่งมาแค่ราคาปิด (เปิด/สูง/ต่ำว่าง) ทำให้ทั้งวันหายไป → เติมด้วยราคาปิด
                    for col in ("Open", "High", "Low"):
                        d[col] = d[col].fillna(d["Close"])
                    if len(d) < 60:
                        continue
                    sym = next(i["s"] for i in uni["items"] if i["y"] == y)
                    with open(os.path.join(d0, sym + ".json"), "w") as f:
                        json.dump({"t": [i.strftime("%Y-%m-%d") for i in d.index], "o": [num(x, 3) for x in d["Open"]],
                                   "h": [num(x, 3) for x in d["High"]], "l": [num(x, 3) for x in d["Low"]],
                                   "c": [num(x, 3) for x in d["Close"]], "v": [int(x) if x == x else 0 for x in d["Volume"]]},
                                  f, separators=(",", ":"))
                except Exception:
                    pass
        time.sleep(1)
    fill_hist_th(uni, d0)
    index_hist(d0)


def index_hist(d0, period="10y"):
    """ดัชนีจริงย้อนหลัง (SET / S&P 500) → hist/_idx.json ใช้ดูทิศทางตลาดก่อนให้สัญญาณซื้อ และเทียบผลกลยุทธ์กับการซื้อดัชนีถือไว้"""
    f = os.path.join(d0, "_idx.json")
    old = load_json(f)
    out = {}
    for m, ys, cn in (("TH", ("^SET.BK", "^SETI"), ".SETI"), ("US", ("^GSPC",), ".SPX")):
        why = []
        for y in ys:
            try:
                d = yf.Ticker(y).history(period=period, interval="1d", auto_adjust=False)["Close"].dropna()
                if len(d) < 250:
                    raise ValueError(f"{len(d)} วัน")
                out[m] = {"t": [i.strftime("%Y-%m-%d") for i in d.index], "c": [round(float(x), 2) for x in d], "src": "Yahoo " + y}
                break
            except Exception as e:
                why.append(f"{y}: {str(e)[:50]}")
        if m not in out:  # สำรอง: ราคาปิดรายวันจาก stooq.com (ไฟล์ CSV สาธารณะ)
            for sq in (("^set",) if m == "TH" else ("^spx",)):
                try:
                    raw = urllib.request.urlopen(urllib.request.Request(f"https://stooq.com/q/d/l/?s={urllib.parse.quote(sq)}&i=d", headers={"User-Agent": UA}), timeout=25).read().decode("utf8", "ignore")
                    rows = [ln.split(",") for ln in raw.strip().splitlines()[1:]]
                    rows = [(r[0], float(r[4])) for r in rows if len(r) >= 5 and r[4] not in ("", "null")]
                    cut = (dt.date.today() - dt.timedelta(days=3700)).isoformat()
                    rows = [r for r in rows if r[0] >= cut]
                    if len(rows) < 1000:
                        raise ValueError(f"{len(rows)} วัน")
                    out[m] = {"t": [r[0] for r in rows], "c": [round(r[1], 2) for r in rows], "src": "stooq " + sq}
                    break
                except Exception as e:
                    why.append(f"stooq {sq}: {str(e)[:50]}")
        if m not in out:  # สำรอง: กราฟดัชนีจาก CNBC (ช่วงยาวสุดที่ได้)
            for rg in ("5Y", "10Y", "3Y", "1Y"):  # ต้องเป็นรายวัน (ช่วงยาวบางช่วง CNBC ให้รายสัปดาห์ ใช้คิดเส้นเฉลี่ย 50/200 วันไม่ได้)
                try:
                    url = f"https://ts-api.cnbc.com/harmony/app/charts/{rg}.json?symbol=" + urllib.parse.quote(cn)
                    bars = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=20).read()).get("barData", {}).get("priceBars", [])
                    rows = sorted({b["tradeTime"][:8]: float(b["close"]) for b in bars if b.get("close")}.items())
                    if len(rows) < 250:
                        raise ValueError(f"{len(rows)} วัน")
                    ds = [dt.date(int(k[:4]), int(k[4:6]), int(k[6:8])) for k, _ in rows]
                    gaps = sorted((b - a).days for a, b in zip(ds, ds[1:]))
                    if gaps[len(gaps) // 2] > 3:
                        raise ValueError(f"รายสัปดาห์ ({gaps[len(gaps) // 2]} วัน)")
                    out[m] = {"t": [k[:4] + "-" + k[4:6] + "-" + k[6:8] for k, _ in rows], "c": [round(v, 2) for _, v in rows], "src": "CNBC " + cn + " " + rg}
                    break
                except Exception as e:
                    why.append(f"CNBC {rg}: {str(e)[:50]}")
        if m not in out:
            ERRORS.append(f"index {m}: " + " / ".join(why))
            if old.get(m):
                out[m] = old[m]
    if out:
        with open(f, "w") as fh:
            json.dump(out, fh, separators=(",", ":"))


def load_json(f):
    try:
        with open(f) as fh:
            return json.load(fh)
    except Exception:
        return {}


def fill_hist_th(uni, d0):
    """หุ้นไทยที่ Yahoo ส่งราคาว่างมาหลายวัน (เช่น BANPU ตั้งแต่ ส.ค.) เติมแท่งรายวันที่ขาดจาก CNBC
    ต่อเฉพาะเมื่อราคาวันที่ซ้อนกันตรงกัน (ต่างไม่เกิน 3%) ไม่ตรง = ไม่เติม ดีกว่าใส่ราคาผิด"""
    last = {}
    for i in uni["items"]:
        f = os.path.join(d0, i["s"] + ".json")
        if i["m"] == "TH" and os.path.exists(f):
            try:
                last[i["s"]] = json.load(open(f))["t"][-1]
            except Exception:
                pass
    if not last:
        return
    newest = max(last.values())
    cut = (dt.date.fromisoformat(newest) - dt.timedelta(days=3)).isoformat()
    fixed = []
    for sym, d in last.items():
        if d >= cut or not re.fullmatch(r"[A-Z0-9]+", plain(sym)):
            continue
        try:
            url = "https://ts-api.cnbc.com/harmony/app/charts/1Y.json?symbol=" + urllib.parse.quote(plain(sym) + "-TH")
            bars = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15).read()).get("barData", {}).get("priceBars", [])
            f = os.path.join(d0, sym + ".json"); j = json.load(open(f))
            rows = [(b["tradeTime"][:4] + "-" + b["tradeTime"][4:6] + "-" + b["tradeTime"][6:8], float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), int(b.get("volume") or 0)) for b in bars]
            ov = [r for r in rows if r[0] == j["t"][-1]]
            if not ov or abs(ov[0][4] / j["c"][-1] - 1) > 0.03:
                ERRORS.append(f"hist fill {sym}: ราคาวันที่ซ้อนกันไม่ตรงหรือไม่มี ไม่เติม")
                continue
            add = [r for r in rows if r[0] > j["t"][-1]]
            for r in add:
                for k, v in zip("tohlcv", r):
                    j[k].append(v if k in "tv" else num(v, 3))
            if add:
                json.dump(j, open(f, "w"), separators=(",", ":")); fixed.append(f"{sym}+{len(add)}")
        except Exception as e:
            ERRORS.append(f"hist fill {sym}: {str(e)[:60]}")
    if fixed:
        print("hist fill จาก CNBC:", ", ".join(fixed[:20]))
