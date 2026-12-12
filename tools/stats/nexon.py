"""넥슨 오버워치 공식 영웅 통계(https://overwatch.nexon.com/hero/rate) 읽기.

페이지는 Nuxt 서버 렌더링이라 필터 목록(티어·맵…)과 영웅 목록(역할·색·사진)이
__NUXT_DATA__ 스크립트 안에 devalue 형식으로 들어 있다. 그걸 풀어서 쓴다.

통계 숫자: 2026-12-09(시즌 6 시작)부터 페이지에 안 들어 있고 브라우저가 따로 받는다
(overwatch-api.nexon.com/Labs/rates). 그래서 숫자는 그 주소에서 받는다.
  rates 쿼리: season(현재 시즌 값), queueType(0 빠른 대전, 2 경쟁전), tier(0 전체 ~ 8 그랜드마스터),
             map('all' 또는 맵의 hexValue), region, input
"""
import json
import re
import time
import urllib.parse
import urllib.request

BASE_URL = "https://overwatch.nexon.com/hero/rate"
RATES_URL = "https://overwatch-api.nexon.com/Labs/rates"
# 넥슨 화면 코드와 같은 대응 (all 0 … grandmaster 8, champion은 grandmaster와 같은 칸)
TIER = {"all": 0, "bronze": 1, "silver": 2, "gold": 3, "platinum": 4, "emerald": 5,
        "diamond": 6, "master": 7, "grandmaster": 8, "champion": 8}
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ow-map-picker/1.0 (personal use)"

_NUXT_DATA_RE = re.compile(
    r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.S
)

# devalue 특수 값: -1 undefined, -2 hole, -3 NaN, -4 +Inf, -5 -Inf, -6 -0
_SPECIAL = {-1: None, -2: None, -3: float("nan"), -4: float("inf"), -5: float("-inf"), -6: -0.0}
_WRAPPERS = {"Reactive", "ShallowReactive", "Ref", "ShallowRef", "EmptyRef", "EmptyShallowRef"}


def _decode(flat):
    cache = {}

    def hydrate(i):
        if isinstance(i, int) and i < 0:
            return _SPECIAL.get(i)
        if i in cache:
            return cache[i]
        v = flat[i]
        if isinstance(v, list):
            if v and isinstance(v[0], str) and len(v) >= 1 and (v[0] in _WRAPPERS or v[0] in ("Set", "Map", "Date", "BigInt", "null")):
                tag = v[0]
                if tag in ("EmptyRef", "EmptyShallowRef"):
                    out = None
                elif tag in _WRAPPERS:
                    out = hydrate(v[1])
                elif tag == "Set":
                    out = [hydrate(x) for x in v[1:]]
                elif tag == "Map":
                    out = {str(hydrate(v[k])): hydrate(v[k + 1]) for k in range(1, len(v), 2)}
                elif tag == "Date":
                    out = v[1]
                elif tag == "BigInt":
                    out = int(v[1])
                else:  # null-prototype object
                    out = {v[k]: hydrate(v[k + 1]) for k in range(1, len(v), 2)}
                cache[i] = out
                return out
            out = []
            cache[i] = out
            out.extend(hydrate(x) for x in v)
            return out
        if isinstance(v, dict):
            out = {}
            cache[i] = out
            for k, x in v.items():
                out[k] = hydrate(x)
            return out
        cache[i] = v
        return v

    return hydrate(0)


def _get(url, retries=3, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "ko-KR", **(headers or {})})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8")
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(2 * (attempt + 1))


def fetch_page(params=None, retries=3):
    url = BASE_URL
    if params:
        url += "?" + urllib.parse.urlencode(params)
    html = _get(url, retries)
    m = _NUXT_DATA_RE.search(html)
    if not m:
        raise RuntimeError("__NUXT_DATA__를 찾지 못함 (페이지 구조가 바뀌었을 수 있음)")
    return _decode(json.loads(m.group(1)))


def _find_key(obj, key):
    """중첩 구조에서 key를 가진 첫 dict 값을 찾는다."""
    stack = [obj]
    seen = set()
    while stack:
        o = stack.pop()
        if id(o) in seen:
            continue
        seen.add(id(o))
        if isinstance(o, dict):
            if key in o:
                return o[key]
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return None


_page = None  # 페이지에서 읽은 (필터, 영웅 정보, 현재 시즌). 한 번만 받는다


def _page_info():
    global _page
    if _page is None:
        data = fetch_page()
        payload = data.get("data", {}) if isinstance(data, dict) else {}
        filters = _find_key(payload, "hero-rate-filters")
        filters = (filters or {}).get("data", filters) or {}
        meta = _find_key(payload, "hero-rate-heroes")
        meta = meta.get("data", meta) if isinstance(meta, dict) else meta
        heroes = {h["id"]: h for h in (meta or []) if isinstance(h, dict) and h.get("id")}
        seasons = _find_key(payload, "hero-rate-labs-seasons")
        seasons = ((seasons or {}).get("data") or {}).get("list") or []
        season = next((x.get("seasonHex") for x in seasons if x.get("isCurrent")), None)
        _page = (filters, heroes, season)
    return _page


def fetch_rates(params):
    """scrape.py가 쓰던 페이지 쿼리(rq, rank, map, input, region) → rates 목록 (영웅별 heroId, pickRate, winRate, banRate)."""
    filters, _, season = _page_info()
    mk = params.get("map", "all")
    if mk != "all":
        hexes = {m.get("value"): m.get("hexValue") for m in filters.get("maps", [])}
        if not hexes.get(mk):
            raise RuntimeError(f"맵 값을 모름: {mk}")
        mk = hexes[mk]
    q = {"queueType": params.get("rq", "2"), "tier": TIER[params.get("rank", "all")], "map": mk,
         "region": params.get("region", "korea"), "input": params.get("input", "pc")}
    if season:
        q = {"season": season, **q}
    body = json.loads(_get(RATES_URL + "?" + urllib.parse.urlencode(q),
                           headers={"Accept": "application/json", "Referer": BASE_URL, "Origin": "https://overwatch.nexon.com"}))
    if body.get("status") != "success":
        raise RuntimeError(f"넥슨 통계 응답 오류: {body.get('message')}")
    return (body.get("data") or {}).get("list") or []


def get_filters_and_list(params=None):
    """(필터, 영웅 목록). params 없으면 필터만. 영웅 목록 한 줄은 예전 페이지 모양 그대로
    (heroId, name, role, subrole, colorCode, thumbnailUrl, pickRate, winRate, banRate)."""
    filters, meta, _ = _page_info()
    if not params:
        return filters, []
    heroes = []
    for r in fetch_rates(params):
        hid = r.get("heroId")
        m = meta.get(hid) or {}
        heroes.append(dict(heroId=hid, name=m.get("name") or r.get("heroName"), role=m.get("role"),
                           subrole=m.get("subrole"), colorCode=m.get("color"), thumbnailUrl=m.get("thumbnailUrl"),
                           pickRate=r.get("pickRate", 0), winRate=r.get("winRate", 0), banRate=r.get("banRate", 0)))
    return filters, heroes
