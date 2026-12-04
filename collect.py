"""공개 처리기간 수집기.

IRCC·ESDC 공식 페이지에서 처리기간을 가져와 앱이 읽는 JSON 한 개로 정리한다.
개인 정보는 다루지 않는다. 표준 라이브러리만 사용 (GitHub Actions에서 바로 실행).

사용: python3 collect.py [출력 폴더] [--from-dir 내려받은_파일_폴더]
     (기본 출력: public)
     --from-dir: 이미 내려받은 공식 파일로 정리만 한다.
       이전 배포본은 previous-data.json / previous-news.json / history.json.

어떤 출처를 못 받아도(시간 초과 포함) 그 출처의 이전 값을 유지하고,
받은 출처만 갈아끼운 뒤 정상 종료한다. 이미 배포된 파일을 읽지 못하거나
유지할 처리기간이 하나도 없으면 빈 결과는 올리지 않고 실패한다.
"""
import copy
import datetime as dt
import html
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

IRCC_PTIME = "https://www.canada.ca/content/dam/ircc/documents/json/data-ptime-non-country-en.json"
IRCC_PTIME_COUNTRY = "https://www.canada.ca/content/dam/ircc/documents/json/data-ptime-en.json"
IRCC_COUNTRY_NAMES = "https://www.canada.ca/content/dam/ircc/documents/json/data-country-name-en.json"
# 지난번에 올린 파일. 사이트는 매번 통째로 바뀌므로 먼저 받아 와서 이어 쓴다.
# 어떤 출처를 못 받으면 여기 있던 값을 그대로 다시 올린다.
HISTORY_URL = "https://jintaelim.github.io/canada-tracker-data/v1/history.json"
DATA_URL = "https://jintaelim.github.io/canada-tracker-data/v1/data.json"
NEWS_URL = "https://jintaelim.github.io/canada-tracker-data/v1/news.json"
# 배포본은 CDN에 짧게 캐시된다. 같은 날 다시 돌릴 때 방금 올린 파일을 읽게 한다.
PUBLISHED_URLS = {HISTORY_URL, DATA_URL, NEWS_URL}

# GitHub 호스트 러너에서는 www.canada.ca 가 연결만 되고 본문을 안 주는 경우가 있다.
# 한 주소에 60초씩 매달리지 않는다. 정상 응답은 1초 안쪽이다. 시도 2번 × 10초 + 대기 1초.
FETCH_TIMEOUT = 10
FETCH_ATTEMPTS = 2
FETCH_BACKOFF = 1
IRCC_FLPT = "https://www.canada.ca/content/dam/ircc/documents/json/flpt-en.json"
ESDC_LMIA = "https://www.canada.ca/en/employment-social-development/services/foreign-workers/labour-market-impact-assessment-processing-times.html"
IRCC_EE = "https://www.canada.ca/content/dam/ircc/documents/json/ee_rounds_123_en.json"
EE_PAGE = "https://www.canada.ca/en/immigration-refugees-citizenship/corporate/mandate/policies-operational-instructions-agreements/ministerial-instructions/express-entry-rounds.html"
IRB_RPD = "https://www.irb-cisr.gc.ca/en/statistics/protection/Pages/RPDStat{year}.aspx"
# 캐나다 정부 공식 뉴스 피드 (Atom). 제목·요약·날짜·링크만 쓴다
GC_NEWS = "https://api.io.canada.ca/io-server/gc/news/en/v2?dept={dept}&sort=publishedDate&orderBy=desc&pick=40&format=atom"
# IRB는 이 피드에 뉴스를 올리지 않는다 (2026-11 확인). IRCC만
NEWS_DEPTS = {"IRCC": "departmentofcitizenshipandimmigration"}
NEWS_DAYS = 60
IRCC_TOOL = "https://www.canada.ca/en/immigration-refugees-citizenship/services/application/check-processing-times.html"

# 앱 programKey → 공식 데이터 위치
FLPT_PROGRAMS = {
    "ee_cec": "cec",
    "ee_fsw": "fsw",
    "pnp_ee": "pnp-ee",
    "pnp_base": "pnp-base",
    "qsw": "qsw",
    "aip": "aip",
    "caregiver": "caregiver",
    "startup_visa": "startup-visa",
    "self_employed": "self-employed",
    "quebec_business": "quebec-business",
    "pr_spouse_inland": "spousal-canada-roc",
    "pr_spouse_outland": "spousal-abroad-roc",
    "pr_family_outland": "pgp-roc",
    "pr_dependant_outland": "dependants-abroad-roc",
    "protected_persons": "protected-persons-in-canada-roc",
    "humanitarian": "humanitarian-roc",
    "citizenship": "citizen-grants",
    "citizenship_proof": "citizen-proofs",
}
PTIME_PROGRAMS = {
    "pr_card": ("pr_card", "existing_pr"),
    "pr_card_new": ("pr_card", "new_pr"),
    "visitor_inland": ("visitor_inside_canada", "visitor_inside_canada"),
    "visitor_extension": ("visitor_extension", "visitor_extension"),
    "sp_extension": ("study_extension", "study_extension"),
    "wp_extension": ("work_extension", "work_extension"),
    "iec": ("iec", "iec"),
    "sawp": ("sawp", "sawp_current"),
    "ee_fst": ("fed_skilled_trades", "skilled_trades_ee"),
}
# 신청자 국가마다 다른 처리기간 (앱 programKey → 공식 파일 묶음)
COUNTRY_PROGRAMS = {
    "visitor_outland": "visitor-outside-canada",
    "super_visa": "supervisa",
    "sp_outland": "study",
    "wp_outland": "work",
}
LMIA_STREAMS = {
    "Global Talent Stream": "global_talent",
    "Agricultural stream": "agricultural",
    "Seasonal Agricultural Worker Program": "sawp",
    "High-wage stream": "high_wage",
    "Low-wage stream": "low_wage",
    "Permanent resident stream": "permanent_resident",
}
LMIA_PROGRAMS = {"lmia_high_wage": "high_wage"}

WAIT_MONTHS_KEPT = 36  # 신청월별 남은 기간은 최근 3년치만
EE_ROUNDS_KEPT = 200  # Express Entry 초청 회차 (약 2년치, 종류별 비교용)
HISTORY_POINTS_KEPT = 260  # 처리기간 기록은 계열마다 최근 260번 (주 1회 갱신이면 약 5년)


LOCAL_DIR = None
LOCAL_FILES = {
    IRCC_PTIME: "nc.json", IRCC_FLPT: "flpt.json", ESDC_LMIA: "lmia.html", IRCC_EE: "ee.json",
    IRB_RPD.format(year=2025): "rpd2025.html", IRB_RPD.format(year=2026): "rpd2026.html",
    GC_NEWS.format(dept=NEWS_DEPTS["IRCC"]): "news-ircc.xml",
    IRCC_PTIME_COUNTRY: "country.json", IRCC_COUNTRY_NAMES: "country-names.json", HISTORY_URL: "history.json",
    DATA_URL: "previous-data.json", NEWS_URL: "previous-news.json",
}


def _retryable(err: BaseException) -> bool:
    if isinstance(err, FileNotFoundError):
        return False
    if isinstance(err, urllib.error.HTTPError):
        return 500 <= err.code <= 599
    return isinstance(err, (TimeoutError, urllib.error.URLError, ConnectionError, OSError))


def fetch(url: str) -> str:
    if LOCAL_DIR:
        name = LOCAL_FILES.get(url)
        f = LOCAL_DIR / name if name else None
        if f is None or not f.exists():
            raise FileNotFoundError(name or url)
        return f.read_text(encoding="utf-8-sig", errors="replace")
    request_url = url
    if url in PUBLISHED_URLS:
        request_url = f"{url}?cb={int(time.time())}"
    last = None
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        req = urllib.request.Request(request_url, headers={
            "User-Agent": "canada-tracker-collector/1.0 (public processing-time collector)",
            "Accept": "application/json, text/html",
        })
        try:
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as r:
                return r.read().decode("utf-8-sig", errors="replace")
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt >= FETCH_ATTEMPTS or not _retryable(e):
                raise
            print(f"재시도 {attempt}/{FETCH_ATTEMPTS - 1} {url}: {type(e).__name__}: {e}")
            time.sleep(FETCH_BACKOFF)
    raise last


def now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _note(msg: str, *, error=False):
    kind = "ERROR" if error else "WARNING"
    print(f"{kind}: {msg}")
    flat = msg.replace("\r", " ").replace("\n", " ").replace("%", "%25")
    print(f"::{'error' if error else 'warning'}::{flat}")


def load_published(url: str):
    """이미 올려 둔 JSON. 아직 없으면 None. 그 외 오류는 실행을 멈추게 올린다."""
    try:
        return json.loads(fetch(url))
    except FileNotFoundError:
        return None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def fetch_result(key, baseline, *, ok, kept, error=None, status_is_entry=False):
    """출처별 수집 결과. lastSuccessAt 은 그 값을 실제로 받아 온 시각."""
    now = now_iso()
    raw = (baseline or {}).get("fetchStatus") or {}
    prev = raw if status_is_entry else (raw.get(key) or {})
    if ok:
        last = now
    else:
        last = prev.get("lastSuccessAt")
        if not last and kept and baseline is not None:
            last = baseline.get("generatedAt")
    entry = {
        "ok": ok,
        "attemptedAt": now,
        "lastSuccessAt": last,
        "keptPrevious": (not ok) and kept,
    }
    if error is not None:
        entry["error"] = f"{type(error).__name__}: {error}"[:300]
    return entry


def stamp_source(source, entry):
    if not source:
        return source
    source["fetchedAt"] = entry["lastSuccessAt"]
    source["stale"] = not entry["ok"]
    return source


def _run(key, label, baseline, produce, keep, *, status_is_entry=False):
    """성공하면 produce() 값, 실패하면 keep() (없으면 None) 과 상태."""
    try:
        value = produce()
    except Exception as e:  # noqa: BLE001
        kept = keep()
        entry = fetch_result(key, baseline, ok=False, kept=kept is not None, error=e, status_is_entry=status_is_entry)
        last = entry["lastSuccessAt"] or "없음"
        action = "이전 데이터를 유지합니다" if entry["keptPrevious"] else "이전 데이터가 없어 이번 결과에서 빠집니다"
        _note(f"{label} 수집 실패 — {action} (마지막 성공 {last}): {entry['error']}")
        return kept, entry
    entry = fetch_result(key, baseline, ok=True, kept=False, status_is_entry=status_is_entry)
    print(f"{label} 수집 완료")
    return value, entry


def _keep_named(previous, source_name, *extra_keys):
    """이전 programs 와 extra 키, source 객체. 빠지면 None."""
    if not previous:
        return None
    programs = {
        k: copy.deepcopy(v)
        for k, v in (previous.get("programs") or {}).items()
        if v.get("source") == source_name
    }
    srcs = previous.get("sources") or {}
    if not programs or source_name not in srcs:
        return None
    extras = []
    for key in extra_keys:
        if key not in previous:
            return None
        extras.append(copy.deepcopy(previous[key]))
    return (programs, *extras, copy.deepcopy(srcs[source_name]))


def _keep_pair(previous, data_key, source_key):
    if not previous or data_key not in previous or source_key not in (previous.get("sources") or {}):
        return None
    return copy.deepcopy(previous[data_key]), copy.deepcopy(previous["sources"][source_key])


def to_days(text: str):
    """'About 6 months' / '43 days' / '6 weeks' → 일수. 'Not enough data' 등은 None."""
    m = re.search(r"([\d,]+)\s*(day|week|month|year)", text or "", re.I)
    if not m or text.lower().startswith("more than"):
        return None
    n = int(m.group(1).replace(",", ""))
    return round(n * {"day": 1, "week": 7, "month": 30.44, "year": 365.25}[m.group(2).lower()])


def to_int(text: str):
    m = re.search(r"([\d,]+)", text or "")
    return int(m.group(1).replace(",", "")) if m else None


def collect_ptime():
    ptime = json.loads(fetch(IRCC_PTIME))
    programs = {}
    for key, (group, item) in PTIME_PROGRAMS.items():
        text = ptime.get(group, {}).get(item)
        programs[key] = {"text": text, "days": to_days(text), "source": "ircc_ptime"}
    source = {"label": "IRCC 처리기간", "url": IRCC_TOOL, "updated": ptime["default-update"]["lastupdated"]}
    return programs, source


def collect_flpt():
    flpt = json.loads(fetch(IRCC_FLPT))
    programs, wait = {}, {}
    current, waits, ahead = flpt["current-flpt"], flpt["wait-times"], flpt["people-ahead"]
    for key, fk in FLPT_PROGRAMS.items():
        text = current.get(fk)
        programs[key] = {"text": text, "days": to_days(text), "source": "ircc_flpt", "flptKey": fk}
        months = sorted(k.rsplit("-", 1)[1] for k in waits if k.rsplit("-", 1)[0] == fk)[-WAIT_MONTHS_KEPT:]
        wait[fk] = {
            m: {
                "text": waits[f"{fk}-{m}"],
                "monthsLeft": None if "more time" in waits[f"{fk}-{m}"] else to_int(waits[f"{fk}-{m}"]),
                "ahead": to_int(ahead.get(f"{fk}-{m}", "")),
            }
            for m in months
        }
    source = {"label": "IRCC 예상 처리기간", "url": IRCC_TOOL, "updated": flpt["default-update"]["flpt_lastupdated"]}
    return programs, wait, source


MONTHS = ["january", "february", "march", "april", "may", "june", "july",
          "august", "september", "october", "november", "december"]


def iso_date(text: str):
    """'November 4, 2026' → '2026-11-04', 'September 2026' → '2026-09-01'. 모르면 None."""
    m = re.match(r"^\s*([A-Za-z]+)\s+(?:(\d{1,2}),\s*)?(\d{4})\s*$", text or "")
    if not m or m.group(1).lower() not in MONTHS:
        return None
    return f"{m.group(3)}-{MONTHS.index(m.group(1).lower()) + 1:02d}-{int(m.group(2) or 1):02d}"


def collect_countries():
    """국가별 처리기간: {programKey: {국가코드: 일수}}. 처리기간이 없는 나라는 뺀다."""
    raw = json.loads(fetch(IRCC_PTIME_COUNTRY))
    names = json.loads(fetch(IRCC_COUNTRY_NAMES))["country-name"]
    by_country, updated = {}, None
    for key, group in COUNTRY_PROGRAMS.items():
        values = {}
        for code, text in raw.get(group, {}).items():
            if not isinstance(text, str):
                continue
            if code == "lastupdated" or iso_date(text):  # 묶음 안에 날짜가 섞여 있다
                updated = updated or text
                continue
            days = to_days(text)
            if days is not None and code in names:
                values[code] = days
        by_country[key] = values
    used = sorted({c for v in by_country.values() for c in v})
    source = {"label": "IRCC 국가별 처리기간", "url": IRCC_TOOL, "updated": updated or ""}
    # 공식 파일에 '&rsquo;' 같은 HTML 글자가 섞여 있다
    return by_country, {c: html.unescape(names[c]) for c in used}, source


def series_points(programs, by_country, sources):
    """이번에 확인한 값: {계열키: (공식 갱신일, 일수)}. 국가별은 '프로그램키__국가코드'."""
    out = {}
    for key, p in programs.items():
        day = iso_date(sources.get(p["source"], {}).get("updated", ""))
        if day and p.get("days") is not None:
            out[key] = (day, p["days"])
    day = iso_date(sources.get("ircc_ptime_country", {}).get("updated", ""))
    if day:
        for key, values in by_country.items():
            for code, days in values.items():
                out[f"{key}__{code}"] = (day, days)
    return out


def load_history():
    """지난번 기록. 처음이면(파일 없음) 빈 기록, 받다가 실패하면 멈춘다 (기록이 지워지지 않게)."""
    return (load_published(HISTORY_URL) or {}).get("series", {})


def update_history(series, points):
    """공식 갱신일이나 값이 바뀌었을 때만 한 줄 더한다. 같은 갱신일이면 마지막 줄을 고친다."""
    added = 0
    for key, (day, days) in points.items():
        rows = series.setdefault(key, [])
        if rows and rows[-1][0] == day:
            rows[-1][1] = days
        elif not rows or rows[-1][1] != days or rows[-1][0] < day:
            if rows and rows[-1][0] > day:
                continue  # 더 옛날 값은 무시
            rows.append([day, days])
            added += 1
        del rows[:-HISTORY_POINTS_KEPT]
    return added


def write_history(out: Path, series):
    (out / "v1" / "history").mkdir(parents=True, exist_ok=True)
    (out / "v1" / "history.json").write_text(json.dumps({"schemaVersion": 1, "series": series}, separators=(",", ":")), encoding="utf-8")
    # 앱은 보는 계열 하나만 받는다
    for key, rows in series.items():
        (out / "v1" / "history" / f"{key}.json").write_text(json.dumps({"key": key, "points": rows}, separators=(",", ":")), encoding="utf-8")


def _num(cell: str):
    """'1,388' → 1388, '--'(10건 미만 등 비공개) → None"""
    c = cell.replace(",", "").strip()
    return int(c) if c.isdigit() else None


def collect_irb(today: dt.date):
    """IRB 난민보호과(RPD) 국가별 결정 통계: 올해(연중)와 작년. 개인 정보 없음."""
    cols = ["referred", "accepted", "rejected", "abandoned", "withdrawn", "finalized", "pending"]
    years = {}
    for year in (today.year, today.year - 1):
        url = IRB_RPD.format(year=year)
        try:
            page = fetch(url)
        except Exception as e:  # noqa: BLE001  올해 표가 아직 없을 수 있다
            print(f"IRB {year} 통계 없음: {e}")
            continue
        table = re.search(r"<table.*?</table>", page, re.S)
        if not table:
            continue
        table = table.group(0)
        cap = re.search(r"<caption[^>]*>(.*?)</caption>", table, re.S)
        caption = html.unescape(re.sub(r"<[^>]+>|\s+|\u200b", " ", cap.group(1) if cap else "")).strip()
        caption = re.sub(r"\s+", " ", caption)
        head = re.search(r"Pending \(as of ([\d/]+)\)", html.unescape(re.sub(r"<[^>]+>", " ", table)))
        rows, total = {}, None
        for tr in re.findall(r"<tr.*?</tr>", table, re.S):
            cells = [html.unescape(re.sub(r"<[^>]+>|\s+", " ", c)).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S)]
            if len(cells) != 8 or not cells[0] or cells[1] == "Accepted":
                continue
            vals = dict(zip(cols, (_num(c) for c in cells[1:])))
            if cells[0] == "Total":
                total = vals
            elif cells[0] != "(Blank)":
                rows[cells[0]] = vals
        if total and rows:
            years[str(year)] = {
                "period": re.sub(r"^Claims by Country of Alleged Persecution\s*[–-]\s*", "", caption),
                "pendingAsOf": head.group(1) if head else None,
                "url": url,
                "total": total,
                "byCountry": rows,
            }
    if not years:
        raise ValueError("IRB 통계 표를 찾지 못했어요")
    source = {"label": "IRB 난민 심사 통계", "url": IRB_RPD.format(year=max(int(y) for y in years)), "updated": years[max(years)]["period"]}
    return {"rpd": years}, source


def collect_news(today: dt.date):
    """IRCC 공식 뉴스 최근 60일. 행사 일정 안내(media advisories)는 뺀다."""
    import xml.etree.ElementTree as ET
    ns = {"a": "http://www.w3.org/2005/Atom"}
    since = today - dt.timedelta(days=NEWS_DAYS)
    items = []
    for source, dept in NEWS_DEPTS.items():
        feed = ET.fromstring(fetch(GC_NEWS.format(dept=dept)))
        for e in feed.findall("a:entry", ns):
            kind = (e.find("a:category", ns).get("term") if e.find("a:category", ns) is not None else "").lower()
            if kind == "media advisories":
                continue
            day = (e.findtext("a:updated", "", ns) or "")[:10]
            if not day or dt.date.fromisoformat(day) < since:
                continue
            link = e.find("a:link", ns)
            title = html.unescape((e.findtext("a:title", "", ns) or "").strip())
            summary = html.unescape(re.sub(r"<[^>]+>", " ", e.findtext("a:summary", "", ns) or "")).strip()
            summary = re.sub(r"\s+", " ", summary)
            items.append({
                "source": source,
                "type": kind,
                "date": day,
                "title": title,
                "summary": "" if summary == title else summary[:400],
                "url": link.get("href") if link is not None else "",
            })
    items.sort(key=lambda x: x["date"], reverse=True)
    return items


def collect_lmia():
    page = fetch(ESDC_LMIA)
    table = re.search(r"<table.*?</table>", page, re.S).group(0)
    period = re.sub(r"\s+", " ", re.search(r"<caption[^>]*>(.*?)</caption>", table, re.S).group(1)).strip()
    period = re.sub(r"^.*for\s+", "", period)
    streams = {}
    for name, value in re.findall(r"<td>\s*(.*?)\s*</td>\s*<td[^>]*>\s*([\d,]+)\s*</td>", table, re.S):
        if name in LMIA_STREAMS:
            streams[LMIA_STREAMS[name]] = int(value.replace(",", ""))
    if len(streams) != len(LMIA_STREAMS):
        raise ValueError(f"LMIA 표 형식이 바뀌었어요: {streams}")
    programs = {
        key: {
            "text": f"{streams[s]} business days",
            "days": round(streams[s] * 7 / 5),  # 영업일 → 달력일 근사
            "businessDays": streams[s],
            "source": "esdc_lmia",
        }
        for key, s in LMIA_PROGRAMS.items()
    }
    source = {"label": "ESDC LMIA 처리기간", "url": ESDC_LMIA, "updated": period}
    return programs, {"unit": "business_days", "period": period, "streams": streams}, source


def collect_ee():
    rounds = json.loads(fetch(IRCC_EE))["rounds"][:EE_ROUNDS_KEPT]
    out = [
        {"date": r["drawDate"], "name": r["drawName"], "size": to_int(r["drawSize"]), "crs": to_int(r["drawCRS"])}
        for r in rounds
    ]
    source = {"label": "IRCC Express Entry 초청 회차", "url": EE_PAGE, "updated": rounds[0]["drawDateFull"]}
    return {"rounds": out}, source


def _keep_countries(previous):
    if not previous or "byCountry" not in previous or "countries" not in previous:
        return None
    if "ircc_ptime_country" not in (previous.get("sources") or {}):
        return None
    return (
        copy.deepcopy(previous["byCountry"]),
        copy.deepcopy(previous["countries"]),
        copy.deepcopy(previous["sources"]["ircc_ptime_country"]),
    )


def _news_baseline(previous, previous_news):
    """뉴스 파일에 상태가 있으면 그 파일. 없으면 그 파일의 generatedAt, 그것도 없으면 data.json."""
    status = (previous_news or {}).get("fetchStatus") or {}
    if "lastSuccessAt" in status or previous_news is not None:
        return previous_news, "lastSuccessAt" in status
    return previous, False


def _apply_source(sources, key, source, status):
    if source:
        sources[key] = stamp_source(source, status)


def main(argv=None):
    global LOCAL_DIR
    saved_local = LOCAL_DIR
    try:
        return _main(argv)
    finally:
        LOCAL_DIR = saved_local


def _main(argv=None):
    global LOCAL_DIR
    args = list(sys.argv[1:] if argv is None else argv)
    LOCAL_DIR = None
    if "--from-dir" in args:
        i = args.index("--from-dir")
        LOCAL_DIR = Path(args[i + 1])
        del args[i:i + 2]
    out = Path(args[0]) if args else Path(__file__).parent / "public"

    # 배포본을 못 읽으면 빈 사이트로 덮어쓰지 않는다.
    try:
        previous = load_published(DATA_URL)
        previous_news = load_published(NEWS_URL)
        history = load_history()
    except Exception as e:  # noqa: BLE001
        _note(f"이미 배포된 데이터를 받지 못해 파일을 쓰지 않습니다: {type(e).__name__}: {e}", error=True)
        return 1

    programs, sources, fetch_status = {}, {}, {}
    wait, lmia = {}, None
    ee = refugee = by_country = countries = None

    ptime_value, ptime_status = _run(
        "ircc_ptime", "IRCC 처리기간", previous, collect_ptime, lambda: _keep_named(previous, "ircc_ptime"),
    )
    fetch_status["ircc_ptime"] = ptime_status
    if ptime_value:
        got, source = ptime_value
        programs.update(got)
        _apply_source(sources, "ircc_ptime", source, ptime_status)

    flpt_value, flpt_status = _run(
        "ircc_flpt", "IRCC 예상 처리기간", previous, collect_flpt, lambda: _keep_named(previous, "ircc_flpt", "waitByMonth"),
    )
    fetch_status["ircc_flpt"] = flpt_status
    if flpt_value:
        got, wait, source = flpt_value
        programs.update(got)
        _apply_source(sources, "ircc_flpt", source, flpt_status)

    lmia_value, lmia_status = _run(
        "esdc_lmia", "ESDC LMIA", previous, collect_lmia, lambda: _keep_named(previous, "esdc_lmia", "lmia"),
    )
    fetch_status["esdc_lmia"] = lmia_status
    if lmia_value:
        got, lmia, source = lmia_value
        programs.update(got)
        _apply_source(sources, "esdc_lmia", source, lmia_status)

    ee_value, ee_status = _run(
        "ircc_ee", "Express Entry", previous, collect_ee, lambda: _keep_pair(previous, "expressEntry", "ircc_ee"),
    )
    fetch_status["ircc_ee"] = ee_status
    if ee_value:
        ee, source = ee_value
        _apply_source(sources, "ircc_ee", source, ee_status)

    country_value, country_status = _run(
        "ircc_ptime_country", "국가별 처리기간", previous, collect_countries, lambda: _keep_countries(previous),
    )
    fetch_status["ircc_ptime_country"] = country_status
    if country_value:
        by_country, countries, source = country_value
        _apply_source(sources, "ircc_ptime_country", source, country_status)

    refugee_value, refugee_status = _run(
        "irb_rpd", "IRB 통계", previous, lambda: collect_irb(dt.date.today()), lambda: _keep_pair(previous, "refugee", "irb_rpd"),
    )
    fetch_status["irb_rpd"] = refugee_status
    if refugee_value:
        refugee, source = refugee_value
        _apply_source(sources, "irb_rpd", source, refugee_status)

    news_base, news_entry = _news_baseline(previous, previous_news)
    news_value, news_status = _run(
        "news", "뉴스", news_base, lambda: collect_news(dt.date.today()),
        lambda: copy.deepcopy(previous_news) if previous_news else None,
        status_is_entry=news_entry,
    )
    fetch_status["news"] = news_status
    if news_status["ok"]:
        news_doc = {
            "schemaVersion": 1,
            "generatedAt": news_status["lastSuccessAt"],
            "items": news_value,
            "fetchStatus": news_status,
        }
    elif isinstance(news_value, dict):
        news_doc = news_value
        news_doc["fetchStatus"] = news_status
    else:
        news_doc = {
            "schemaVersion": 1,
            "generatedAt": news_status["attemptedAt"],
            "items": [],
            "fetchStatus": news_status,
        }

    if not programs:
        _note("받은 처리기간도 없고 유지할 이전 처리기간도 없어 파일을 쓰지 않습니다.", error=True)
        return 1

    # 이번에 받아 온 출처만 기록에 반영한다. 유지한 값은 새 기록이 아니다.
    fresh_programs = {k: v for k, v in programs.items() if (sources.get(v.get("source")) or {}).get("stale") is False}
    fresh_countries = by_country if (sources.get("ircc_ptime_country") or {}).get("stale") is False else {}
    added = update_history(history, series_points(fresh_programs, fresh_countries or {}, sources))

    (out / "v1").mkdir(parents=True, exist_ok=True)
    (out / "v1" / "news.json").write_text(json.dumps(news_doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"뉴스 {len(news_doc.get('items') or [])}건")
    write_history(out, history)

    missing = [k for k, v in programs.items() if v["days"] is None]
    data = {
        "schemaVersion": 1,
        "generatedAt": now_iso(),
        "fetchStatus": fetch_status,
        "sources": sources,
        "programs": programs,
        "waitByMonth": wait or {},
    }
    if lmia is not None:
        data["lmia"] = lmia
    if ee:
        data["expressEntry"] = ee
    if refugee:
        data["refugee"] = refugee
    if by_country:
        data["byCountry"] = by_country
        data["countries"] = countries
    (out / "v1" / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    # 기한 규칙도 같은 곳에서 내려준다 (앱 업데이트 없이 규칙 교체용)
    # 앱의 assets/deadline-rules.v1.json 과 같은 내용을 유지한다 (규칙을 바꾸면 두 곳 다 갱신)
    rules = Path(__file__).parent / "deadline-rules.json"
    shutil.copy(rules, out / "v1" / "deadline-rules.json")

    stale = [k for k, v in fetch_status.items() if not v["ok"]]
    print(f"history 계열 {len(history)} · 새 기록 {added}")
    print(f"programs {len(programs)} · waitByMonth {sum(len(v) for v in (wait or {}).values())} · 값 없음 {missing or '없음'}")
    print(f"오래된 출처: {', '.join(stale) if stale else '없음'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
