"""
Listed-company universe: every company on NSE (main board + SME) and BSE.

Sources (all published by the exchanges themselves):
  * NSE  EQUITY_L.csv              - all NSE main-board equities (symbol, name, ISIN)
  * NSE  SME_EQUITY_L.csv          - NSE Emerge (SME) equities
  * NSE  ind_niftytotalmarket_list - industry classification for ~750 companies
  * BSE  ListofScripData API       - all active BSE equities (code, ISIN, industry, mcap)
  * Angel One scrip master         - instrument tokens (only if Angel One is configured)

Companies are joined across exchanges by ISIN, so "Reliance" is ONE row with
both NSE symbol RELIANCE and BSE code 500325. Re-synced weekly (and on demand
from Settings), so new listings appear automatically.
"""
from __future__ import annotations

import csv
import io
import logging
import re
from pathlib import Path
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import BASE_DIR, config
from ..models import Stock, get_state, set_state, utcnow
from .market_data.base import ProviderError
from .market_data.nse_public import BSE_API, NSE, NSE_ARCHIVES, bse_client, nse_client, num

log = logging.getLogger(__name__)

SEED_FILE = BASE_DIR / "data" / "seed_stocks.csv"

SECTORS = [
    "Banking", "Financial Services", "Information Technology", "Automobile", "Pharmaceuticals",
    "Healthcare", "FMCG", "Energy", "Oil and Gas", "Infrastructure", "Metals", "Telecommunications",
    "Real Estate", "Consumer Durables", "Chemicals", "Manufacturing", "Others",
]

# Order matters: first match wins (e.g. "bank" before "finance").
_SECTOR_RULES: list[tuple[str, str]] = [
    (r"\bbank", "Banking"),
    (r"pharma|drug|formulation|api manufactur|bulk drug", "Pharmaceuticals"),
    (r"hospital|health ?care|diagnostic|medical|clinic|life ?science", "Healthcare"),
    (r"broadcast|\bmedia\b|entertainment|\bfilms?\b|publishing|advertising", "Others"),
    (r"software|information technology|\bit\b|it enabled|computer|data processing|internet|e-commerce|digital", "Information Technology"),
    (r"telecom|cellular|tower", "Telecommunications"),
    (r"automobile|auto comp|auto ancill|\btyres?\b|\btires?\b|two.?wheel|passenger car|commercial vehicle|tractor", "Automobile"),
    (r"\boil\b|\bgas\b|petroleum|refiner|\blpg\b|\blng\b|consumable fuel|\bcoal\b", "Oil and Gas"),
    (r"\bpower\b|electric util|renewable|solar|\bwind\b|energy|transmission", "Energy"),
    (r"insurance|financ|nbfc|asset manag|broking|capital market|stock exchange|housing finance|microfinance|investment|holding compan|credit", "Financial Services"),
    (r"realty|real estate|residential|commercial project|property|construction - real", "Real Estate"),
    (r"steel|metal|alumin|copper|\bzinc\b|mining|\biron\b|ferro|mineral", "Metals"),
    (r"cement|construction|infrastructure|\broads?\b|\bports?\b|transport|airport|logistic|shipping|railway", "Infrastructure"),
    (r"consumer durable|electronic|appliance|household|furniture|jewel|watch|footwear|consumer electronics", "Consumer Durables"),
    (r"fmcg|fast moving|consumer goods|food|beverage|personal care|tobacco|cigarette|dairy|sugar|\btea\b|coffee|packaged|edible|agro product|alcohol|brewer", "FMCG"),
    (r"chemical|fertili|pesticide|agrochem|paint|dye|pigment|petrochem|plastic material|gases", "Chemicals"),
    (r"capital goods|industrial|machinery|manufactur|equipment|textile|garment|apparel|paper|packaging|plastic|rubber|glass|cable|wire|auto|electrical|defence|aerospace|forging|casting|bearings|pumps|compressor", "Manufacturing"),
]


def map_sector(*texts: Optional[str]) -> str:
    """Map exchange industry names (very granular) to the app's 16 sectors."""
    blob = " ".join(t for t in texts if t).lower()
    if not blob.strip():
        return "Others"
    if blob.strip() in {s.lower() for s in SECTORS}:
        return next(s for s in SECTORS if s.lower() == blob.strip())
    for pattern, sector in _SECTOR_RULES:
        if re.search(pattern, blob):
            return sector
    return "Others"


def _norm_headers(row: dict) -> dict:
    return {re.sub(r"[^a-z0-9]", "", (k or "").lower()): (v or "").strip() for k, v in row.items()}


def _csv_rows(text: str) -> list[dict]:
    return [_norm_headers(r) for r in csv.DictReader(io.StringIO(text.lstrip("\ufeff")))]


# ------------------------------------------------------------------ downloads
def fetch_nse_equities() -> list[dict]:
    out = []
    for url in (f"{NSE_ARCHIVES}/content/equities/EQUITY_L.csv",
                f"{NSE_ARCHIVES}/emerge/corporates/content/SME_EQUITY_L.csv"):
        try:
            text = nse_client().get_text(url, referer=f"{NSE}/market-data/securities-available-for-trading")
        except ProviderError as e:
            if "SME" in url:
                log.warning("NSE SME list unavailable: %s", e)
                continue
            raise
        for r in _csv_rows(text):
            sym = r.get("symbol")
            if not sym:
                continue
            out.append({
                "nse_symbol": sym.upper(), "company_name": r.get("nameofcompany") or sym,
                "series": r.get("series"), "isin": (r.get("isinnumber") or "").upper() or None,
                "face_value": num(r.get("facevalue")),
            })
    if len(out) < 500:
        raise ProviderError(f"NSE equity list looks incomplete ({len(out)} rows)")
    return out


def fetch_nse_industries() -> dict[str, str]:
    """{SYMBOL: industry} from NSE index constituent files."""
    for name in ("ind_niftytotalmarket_list.csv", "ind_nifty500list.csv"):
        try:
            text = nse_client().get_text(f"{NSE_ARCHIVES}/content/indices/{name}", referer=NSE + "/")
            rows = _csv_rows(text)
            res = {r["symbol"].upper(): r.get("industry", "") for r in rows if r.get("symbol")}
            if res:
                return res
        except ProviderError as e:
            log.warning("NSE industry list %s unavailable: %s", name, e)
    return {}


def fetch_bse_equities() -> list[dict]:
    data = bse_client().get_json(f"{BSE_API}/BseIndiaAPI/api/ListofScripData/w", params={
        "Group": "", "Scripcode": "", "industry": "", "segment": "Equity", "status": "Active"})
    rows = data if isinstance(data, list) else (data or {}).get("Table") or []
    out = []
    for r in rows:
        code = str(r.get("SCRIP_CD") or "").strip()
        if not code:
            continue
        out.append({
            "bse_code": code, "bse_symbol": (r.get("scrip_id") or "").strip().upper() or None,
            "company_name": (r.get("Issuer_Name") or r.get("Scrip_Name") or "").strip(),
            "isin": (r.get("ISIN_NUMBER") or "").strip().upper() or None,
            "industry": (r.get("INDUSTRY") or "").strip() or None, "bse_group": (r.get("GROUP") or "").strip() or None,
            "face_value": num(r.get("FACE_VALUE")), "market_cap_cr": num(r.get("Mktcap")),
        })
    if len(out) < 500:
        raise ProviderError(f"BSE securities list looks incomplete ({len(out)} rows)")
    return out


# ------------------------------------------------------------------ merge
def _upsert(db: Session, records: list[dict], source: str) -> dict:
    by_isin = {s.isin: s for s in db.scalars(select(Stock).where(Stock.isin.is_not(None)))}
    by_nse = {s.nse_symbol: s for s in db.scalars(select(Stock).where(Stock.nse_symbol.is_not(None)))}
    by_bse = {s.bse_code: s for s in db.scalars(select(Stock).where(Stock.bse_code.is_not(None)))}
    created = updated = 0
    seen_ids = set()
    for rec in records:
        s = ((rec.get("isin") and by_isin.get(rec["isin"])) or (rec.get("nse_symbol") and by_nse.get(rec["nse_symbol"]))
             or (rec.get("bse_code") and by_bse.get(rec["bse_code"])))
        if s is None:
            s = Stock(company_name=rec.get("company_name") or rec.get("nse_symbol") or rec.get("bse_code"))
            db.add(s)
            created += 1
        else:
            updated += 1
        for f in ("company_name", "nse_symbol", "bse_code", "bse_symbol", "isin", "series", "industry",
                  "bse_group", "face_value", "market_cap_cr", "angel_token_nse", "angel_token_bse"):
            v = rec.get(f)
            if v not in (None, ""):
                if f == "company_name" and s.company_name and rec.get("nse_symbol") is None and s.nse_symbol:
                    continue   # keep NSE's company name when BSE spells it differently
                setattr(s, f, v)
        s.exchange = "BOTH" if (s.nse_symbol and s.bse_code) else ("NSE" if s.nse_symbol else "BSE")
        s.sector = map_sector(rec.get("sector"), s.industry)
        s.source = source
        s.is_active = True
        db.flush()
        if s.isin:
            by_isin[s.isin] = s
        if s.nse_symbol:
            by_nse[s.nse_symbol] = s
        if s.bse_code:
            by_bse[s.bse_code] = s
        seen_ids.add(s.id)
    return {"created": created, "updated": updated, "seen_ids": seen_ids}


def sync_universe(db: Session) -> dict:
    """Download and merge the NSE + BSE company lists. Safe to run repeatedly."""
    report: dict = {"started_at": utcnow().isoformat() + "Z", "sources": {}}
    records: dict[str, dict] = {}

    def key(rec):  # merge NSE and BSE rows of the same company by ISIN
        return rec.get("isin") or f"NSE:{rec['nse_symbol']}"

    nse_ok = bse_ok = False
    try:
        nse_rows = fetch_nse_equities()
        industries = fetch_nse_industries()
        for r in nse_rows:
            ind = industries.get(r["nse_symbol"])
            if ind:
                r["sector"] = ind
            records[key(r)] = r
        report["sources"]["nse"] = {"ok": True, "count": len(nse_rows), "industry_count": len(industries)}
        nse_ok = True
    except ProviderError as e:
        report["sources"]["nse"] = {"ok": False, "error": str(e)}
    try:
        bse_rows = fetch_bse_equities()
        for r in bse_rows:
            k = r.get("isin") or f"BSE:{r['bse_code']}"
            if k in records:
                base = records[k]
                for f, v in r.items():
                    if f == "company_name" or v in (None, ""):
                        continue
                    if f == "industry" or not base.get(f):
                        base[f] = v
            else:
                records[k] = r
        report["sources"]["bse"] = {"ok": True, "count": len(bse_rows)}
        bse_ok = True
    except ProviderError as e:
        report["sources"]["bse"] = {"ok": False, "error": str(e)}

    if config.configured_integrations()["angelone"] and records:
        try:
            from .market_data.angelone import download_scrip_master, load_equity_tokens
            toks = load_equity_tokens(download_scrip_master())
            for r in records.values():
                if r.get("nse_symbol"):
                    r["angel_token_nse"] = toks["nse"].get(r["nse_symbol"])
                if r.get("bse_code"):
                    r["angel_token_bse"] = toks["bse"].get(r["bse_code"])
            report["sources"]["angel_tokens"] = {"ok": True}
        except Exception as e:  # noqa: BLE001
            report["sources"]["angel_tokens"] = {"ok": False, "error": str(e)}

    if not records:
        report["ok"] = False
        report["message"] = "Could not download the NSE or BSE company list (see errors)."
        set_state(db, "universe_sync", report)
        db.commit()
        return report

    res = _upsert(db, list(records.values()), "sync")
    if nse_ok and bse_ok:
        # companies that disappeared from both lists are delisted/suspended
        db.execute(update(Stock).where(Stock.id.not_in(res["seen_ids"])).values(is_active=False))
    report.update({"ok": True, "created": res["created"], "updated": res["updated"],
                   "total_active": len(res["seen_ids"]), "finished_at": utcnow().isoformat() + "Z"})
    set_state(db, "universe_sync", report)
    db.commit()
    log.info("Universe sync: %s", {k: v for k, v in report.items() if k != "sources"})
    return report


def load_seed(db: Session, path: Path = SEED_FILE) -> int:
    """Fallback ONLY for first run / test mode when the exchanges are unreachable.
    These rows are marked source='seed' and are replaced by the real sync."""
    if not path.exists():
        return 0
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    recs = [{"nse_symbol": r["nse_symbol"].upper() or None, "bse_code": r.get("bse_code") or None,
             "isin": r.get("isin") or None, "company_name": r["company_name"], "sector": r.get("sector"),
             "industry": r.get("industry") or None} for r in rows]
    res = _upsert(db, recs, "seed")
    db.commit()
    return res["created"]


def universe_needs_sync(db: Session) -> bool:
    st = get_state(db, "universe_sync") or {}
    if not st.get("ok"):
        return True
    from datetime import datetime, timedelta
    try:
        last = datetime.fromisoformat(st["finished_at"].rstrip("Z"))
    except (KeyError, ValueError):
        return True
    return utcnow() - last > timedelta(days=config.universe_sync_days)
