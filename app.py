"""
智慧通勤決策支援系統（Streamlit 版）
------------------------------------------------
資料層：地點／捷運站資料（靜態）＋即時資料（TDX YouBike、中央氣象署天氣；公車到站可手動輸入或模擬）
模型層：方案生成（單一交通方式＋YouBike 接捷運的混合方案）→ 屬性計算（含天氣調整）
        → 可行性檢查 → SAW 加權評分排序
        → 推薦理由（和第二名比較）→ 權重敏感度分析（推薦穩定度）
        權重來源：三種預設偏好、自訂滑桿，或 AHP 兩兩比較（含一致性檢驗）
介面層：下拉選單選起訖點、選擇偏好、真實地圖（OpenStreetMap）顯示各交通方式路線

執行方式：streamlit run app.py
"""
import math
import os
import random
import zlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import folium
import pandas as pd
import requests
import streamlit as st
from streamlit_folium import st_folium

st.set_page_config(page_title="智慧通勤決策支援系統", page_icon="🚌", layout="wide")

# =========================================================
# 1. 靜態資料：捷運站、地點
# =========================================================
# 捷運路線代碼：R 淡水信義線、BL 板南線、G 松山新店線、O 中和新蘆線、BR 文湖線
LINE_NAME = {"R": "淡水信義線", "BL": "板南線", "G": "松山新店線", "O": "中和新蘆線", "BR": "文湖線"}
MRT = {
    "台北車站": ((25.0463, 121.5171), ["R", "BL"]),
    "西門": ((25.0421, 121.5083), ["BL", "G"]),
    "龍山寺": ((25.0353, 121.4999), ["BL"]),
    "中正紀念堂": ((25.0327, 121.5182), ["R", "G"]),
    "古亭": ((25.0263, 121.5229), ["G", "O"]),
    "台電大樓": ((25.0207, 121.5287), ["G"]),
    "公館": ((25.0147, 121.5343), ["G"]),
    "大安森林公園": ((25.0335, 121.5354), ["R"]),
    "科技大樓": ((25.0262, 121.5436), ["BR"]),
    "忠孝新生": ((25.0423, 121.5330), ["BL", "O"]),
    "國父紀念館": ((25.0413, 121.5578), ["BL"]),
    "台北101/世貿": ((25.0330, 121.5654), ["R"]),
    "象山": ((25.0328, 121.5697), ["R"]),
    "劍潭": ((25.0849, 121.5251), ["R"]),
    "松山": ((25.0500, 121.5778), ["G"]),
    "松山機場": ((25.0630, 121.5517), ["BR"]),
    "動物園": ((24.9983, 121.5794), ["BR"]),
}

# 地點：名稱 → (座標, 最近捷運站)。要新增地點，在這裡加一行即可。
PLACES = {
    "台北車站": ((25.0478, 121.5170), "台北車站"),
    "台北101": ((25.0340, 121.5645), "台北101/世貿"),
    "台北大巨蛋": ((25.0436, 121.5600), "國父紀念館"),
    "國父紀念館": ((25.0400, 121.5602), "國父紀念館"),
    "中正紀念堂": ((25.0347, 121.5218), "中正紀念堂"),
    "西門町": ((25.0428, 121.5065), "西門"),
    "龍山寺": ((25.0372, 121.4999), "龍山寺"),
    "華山1914文創園區": ((25.0441, 121.5294), "忠孝新生"),
    "大安森林公園": ((25.0300, 121.5358), "大安森林公園"),
    "象山步道": ((25.0277, 121.5707), "象山"),
    "饒河街觀光夜市": ((25.0510, 121.5775), "松山"),
    "士林夜市": ((25.0880, 121.5241), "劍潭"),
    "松山機場": ((25.0636, 121.5518), "松山機場"),
    "台北市立動物園": ((24.9984, 121.5810), "動物園"),
    "臺灣大學": ((25.0170, 121.5395), "公館"),
    "臺灣師範大學": ((25.0262, 121.5274), "古亭"),
    "捷運科技大樓站": ((25.0262, 121.5436), "科技大樓"),
    # 下面三個地點離捷運站較遠，適合展示「YouBike 接捷運」的混合方案（座標為示意值）
    "政治大學": ((24.9869, 121.5765), "動物園"),
    "臺北醫學大學": ((25.0265, 121.5616), "台北101/世貿"),
    "臺灣科技大學": ((25.0133, 121.5413), "公館"),
}

MODE = {"walk": ("步行", "#6f7a83"), "bus": ("公車", "#2f6fd6"), "mrt": ("捷運", "#d6453d"), "yb": ("YouBike", "#e89b13")}
CRIT = [("T", "時間"), ("C", "費用"), ("W", "步行"), ("N", "轉乘"), ("R", "可靠度")]
PRESET = {
    "最省時間": [0.50, 0.10, 0.10, 0.15, 0.15],
    "最省錢": [0.15, 0.50, 0.10, 0.10, 0.15],
    "少走路": [0.15, 0.10, 0.45, 0.15, 0.15],
}

# 估算用參數（可依實測調整）
WALK_SPEED = 80     # 公尺／分鐘
BIKE_SPEED = 250    # 公尺／分鐘（約 15 km/h）
BUS_SPEED = 300     # 公尺／分鐘（約 18 km/h，含停靠）
MRT_SPEED = 550     # 公尺／分鐘（約 33 km/h，含停站）
MRT_WAIT = 3        # 捷運平均等車（班距約 6 分鐘的一半）
TRANSFER_MIN = 5    # 捷運每次轉乘增加的時間
BUS_WALK = 200      # 走到公車站／下車後步行的距離（公尺）
MAX_WALK = 3000     # 全程步行方案的距離上限（公尺）
BUS_FARE = 15       # 台北市公車一段票（全票）
BUS_HEADWAY = 10    # 趕不上這班公車時，假設下一班再等 10 分鐘
YB_MATCH_M = 500    # 地點附近 500 公尺內找不到 YouBike 站，就不產生 YouBike 方案

# 標準化的「有意義差距」：差距小於這個值時，不會被放大成 0 分與 1 分的差別
# （例：兩方案只差 2 分鐘，min-max 會讓一個 1 分、一個 0 分，太誇張）
MIN_RANGE = {"T": 10, "C": 15, "W": 500, "N": 1}
CLOSE_CALL = 0.05   # 第一、二名分數差距小於這個值，推薦理由會提醒兩者接近
MIX_MIN_WALK = 400  # 走到捷運站超過 400 公尺，才產生「YouBike 接捷運」的混合方案

# 天氣調整：(步行與騎車時間倍數, YouBike 可靠度倍數)
# 下雨時撐傘走得慢、騎車要放慢，所以步行和騎 YouBike 的時間變長；騎車也更不安全，可靠度下降。
# 註：不直接放大「步行距離」，因為標準化是方案之間相比，所有方案的步行距離一起放大，排名幾乎不會變。
WEATHER = {"晴／多雲": (1.0, 1.0), "小雨": (1.3, 0.7), "大雨": (1.6, 0.4)}
CWA_STATION = "466920"  # 中央氣象署 臺北 氣象站


def dist_m(a, b):
    """兩點直線距離（公尺）。"""
    dy = (a[0] - b[0]) * 111_000
    dx = (a[1] - b[1]) * 111_000 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)


def mrt_transfers(a, b):
    """依起訖站所屬路線估算轉乘次數。"""
    la, lb = set(MRT[a][1]), set(MRT[b][1])
    if la & lb:
        return 0
    direct = {"R", "BL", "G", "O"}  # 這四條線彼此都有直接轉乘站
    links = {("BR", "R"), ("BR", "BL"), ("BR", "G")}  # 文湖線：大安、忠孝復興、南京復興
    for x in la:
        for y in lb:
            if (x in direct and y in direct) or (x, y) in links or (y, x) in links:
                return 1
    return 2


def mrt_fare(meters):
    """台北捷運票價估算：5 公里內 20 元，之後每 3 公里加 5 元，上限 65 元。"""
    km = meters / 1000
    return 20 if km <= 5 else min(65, 20 + 5 * math.ceil((km - 5) / 3))


def yb_fare(minutes):
    """YouBike 2.0（台北）：前 30 分鐘 5 元，之後每 30 分鐘 10 元（示意）。"""
    return 5 if minutes <= 30 else 5 + 10 * math.ceil((minutes - 30) / 30)


# =========================================================
# 2. 外部服務：OpenStreetMap 路徑、TDX 即時資料
# =========================================================
OSRM = {"walk": "routed-foot", "yb": "routed-bike", "bus": "routed-car"}


@st.cache_data(ttl=86400, show_spinner=False)
def _road_api(mode, a, b):
    """向 OpenStreetMap 路徑服務取得沿道路的路線與距離。失敗會丟出例外，所以失敗結果不會被快取。"""
    url = f"https://routing.openstreetmap.de/{OSRM[mode]}/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}?overview=full&geometries=geojson"
    r = requests.get(url, timeout=6)
    r.raise_for_status()
    route = r.json()["routes"][0]
    path = [(lat, lng) for lng, lat in route["geometry"]["coordinates"]]
    return path, round(route["distance"])


def road(mode, a, b):
    """沿道路的路線與距離；路徑服務連不到時以直線 ×1.3 估算（下次重新整理會再試）。"""
    try:
        path, meters = _road_api(mode, a, b)
        return path, meters, True
    except Exception:
        return [a, b], round(dist_m(a, b) * 1.3), False


def secret(name):
    """先讀 .streamlit/secrets.toml，沒有再讀環境變數。"""
    try:
        return st.secrets[name]
    except Exception:
        return os.getenv(name)


def tdx_keys():
    cid, sec = secret("TDX_CLIENT_ID"), secret("TDX_CLIENT_SECRET")
    return (cid, sec) if cid and sec else None


def rain_level(text):
    """把中央氣象署的天氣描述（例如「陰有雨」「有雷雨」）轉成 WEATHER 的三個等級。"""
    if not text or str(text).strip() in ("-99", ""):
        return None
    t = str(text)
    if any(x in t for x in ("雷", "大雨", "豪雨")):
        return "大雨"
    if "雨" in t:
        return "小雨"
    return "晴／多雲"


def parse_cwa(data):
    """從中央氣象署「自動氣象站-氣象觀測資料」（O-A0003-001）取出天氣描述、氣溫和觀測時間。"""
    s = data["records"]["Station"][0]
    we = s["WeatherElement"]
    return {"station": s.get("StationName", "臺北"), "text": we.get("Weather"),
            "temp": we.get("AirTemperature"), "time": s.get("ObsTime", {}).get("DateTime", "")}


@st.cache_data(ttl=600, show_spinner=False)
def cwa_weather(key):
    """中央氣象署臺北站即時觀測（10 分鐘更新一次）。"""
    r = requests.get("https://opendata.cwa.gov.tw/api/v1/rest/datastore/O-A0003-001",
                     params={"Authorization": key, "StationId": CWA_STATION, "format": "JSON"}, timeout=10)
    r.raise_for_status()
    return parse_cwa(r.json())


@st.cache_data(ttl=3600, show_spinner=False)
def tdx_token(cid, sec):
    r = requests.post(
        "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token",
        data={"grant_type": "client_credentials", "client_id": cid, "client_secret": sec},
        timeout=10,
    )
    r.raise_for_status()
    return r.json()["access_token"]


@st.cache_data(ttl=86400, show_spinner=False)
def tdx_stations(cid, sec):
    """台北市 YouBike 站點清單（一天更新一次）。"""
    h = {"authorization": f"Bearer {tdx_token(cid, sec)}"}
    r = requests.get("https://tdx.transportdata.tw/api/basic/v2/Bike/Station/City/Taipei?$format=JSON", headers=h, timeout=15)
    r.raise_for_status()
    data = r.json()
    return [{"uid": s["StationUID"], "name": s["StationName"]["Zh_tw"].replace("YouBike2.0_", ""),
             "p": (s["StationPosition"]["PositionLat"], s["StationPosition"]["PositionLon"])} for s in data]


@st.cache_data(ttl=60, show_spinner=False)
def tdx_availability(cid, sec):
    """台北市 YouBike 即時車位（60 秒更新一次）。"""
    h = {"authorization": f"Bearer {tdx_token(cid, sec)}"}
    r = requests.get("https://tdx.transportdata.tw/api/basic/v2/Bike/Availability/City/Taipei?$format=JSON", headers=h, timeout=15)
    r.raise_for_status()
    out = {}
    for a in r.json():
        if a.get("ServiceStatus", 1) != 1:  # 0 停止營運、2 暫停營運：當作借不到也還不了
            out[a["StationUID"]] = (0, 0)
        else:
            out[a["StationUID"]] = (a.get("AvailableRentBikes", 0) or 0, a.get("AvailableReturnBikes", 0) or 0)
    return out


# =========================================================
# 3. 模型：方案生成、SAW 評分、推薦理由
# =========================================================
def yb_near(p, stations, sim_id, sim_name, offset=(0.0008, 0.0006)):
    """找座標 p 最近的 YouBike 站（500 公尺內）；沒有 TDX 資料時用旁邊的示意站。"""
    if stations:
        s = min(stations, key=lambda x: dist_m(p, x["p"]))
        if dist_m(p, s["p"]) > YB_MATCH_M:
            return None
        return {"id": s["uid"], "name": s["name"], "p": s["p"]}
    return {"id": sim_id, "name": sim_name, "p": (p[0] + offset[0], p[1] + offset[1])}


def yb_station(place, stations):
    return yb_near(PLACES[place][0], stations, f"sim-{place}", f"{place}附近站")


def yb_at_mrt(name, stations):
    return yb_near(MRT[name][0], stations, f"sim-mrt-{name}", f"捷運{name}站旁", offset=(-0.0006, 0.0005))


def yb_seg(a, b):
    bk, mb, _ = road("yb", a["p"], b["p"])
    return {"m": "yb", "dist": mb, "t": max(1, round(mb / BIKE_SPEED)), "from": a, "to": b, "pts": bk}


def mrt_seg(sa, sb):
    pa, pb = MRT[sa][0], MRT[sb][0]
    track = dist_m(pa, pb) * 1.25
    n = mrt_transfers(sa, sb)
    return {"m": "mrt", "a": sa, "b": sb, "dist": round(track), "n": n,
            "t": round(track / MRT_SPEED) + n * TRANSFER_MIN, "pts": [pa, pb]}


def walk_seg(a, b):
    path, m, _ = road("walk", a, b)
    return {"m": "walk", "d": m, "pts": path}


def generate(o, d, stations):
    """依起訖點座標自動產生方案：步行、YouBike、捷運、公車，
    以及走到捷運站太遠時的混合方案（YouBike＋捷運、捷運＋YouBike、YouBike＋捷運＋YouBike）。"""
    po, pdd = PLACES[o][0], PLACES[d][0]
    alts = []

    # 步行（超過 MAX_WALK 公尺就不列入，避免不合理的方案影響標準化）
    path, m, _ = road("walk", po, pdd)
    if m <= MAX_WALK:
        alts.append({"name": "步行", "seg": [{"m": "walk", "d": m, "pts": path}]})

    # YouBike：走到最近站 → 騎到終點最近站 → 走到終點
    ya, yb = yb_station(o, stations), yb_station(d, stations)
    if ya and yb and ya["id"] != yb["id"]:
        w1, m1, _ = road("walk", po, ya["p"])
        bk, mb, _ = road("yb", ya["p"], yb["p"])
        w2, m2, _ = road("walk", yb["p"], pdd)
        alts.append({"name": "YouBike", "seg": [
            {"m": "walk", "d": m1, "pts": w1},
            {"m": "yb", "dist": mb, "t": max(1, round(mb / BIKE_SPEED)), "from": ya, "to": yb, "pts": bk},
            {"m": "walk", "d": m2, "pts": w2}]})

    # 捷運：走到最近站 → 搭乘 → 走到終點
    sa, sb = PLACES[o][1], PLACES[d][1]
    if sa != sb:
        first, ride, last = walk_seg(po, MRT[sa][0]), mrt_seg(sa, sb), walk_seg(MRT[sb][0], pdd)
        alts.append({"name": "捷運", "seg": [first, ride, last]})

        # 混合方案：起點或終點離捷運站超過 MIX_MIN_WALK，改用 YouBike 接駁
        head = tail = None
        if first["d"] > MIX_MIN_WALK:
            ya, ym = yb_station(o, stations), yb_at_mrt(sa, stations)
            if ya and ym and ya["id"] != ym["id"]:
                head = [walk_seg(po, ya["p"]), yb_seg(ya, ym), walk_seg(ym["p"], MRT[sa][0])]
        if last["d"] > MIX_MIN_WALK:
            ym, yd = yb_at_mrt(sb, stations), yb_station(d, stations)
            if ym and yd and ym["id"] != yd["id"]:
                tail = [walk_seg(MRT[sb][0], ym["p"]), yb_seg(ym, yd), walk_seg(yd["p"], pdd)]
        if head:
            alts.append({"name": "YouBike＋捷運", "seg": head + [ride, last]})
        if tail:
            alts.append({"name": "捷運＋YouBike", "seg": [first, ride] + tail})
        if head and tail:
            alts.append({"name": "YouBike＋捷運＋YouBike", "seg": head + [ride] + tail})

    # 公車：步行到站 → 沿道路行駛 → 下車步行（路線為估算）
    path, mb, _ = road("bus", po, pdd)
    alts.append({"name": "公車", "seg": [
        {"m": "walk", "d": BUS_WALK, "pts": [po]},
        {"m": "bus", "id": f"{o}>{d}", "a": f"{o}附近站牌", "b": f"{d}附近站牌", "dist": mb,
         "t": max(2, round(mb / BUS_SPEED)), "pts": path},
        {"m": "walk", "d": BUS_WALK, "pts": [pdd]}]})
    return alts


def y_score(n):
    return 1.0 if n >= 5 else 0.6 if n >= 1 else 0.2


def attributes(alt, rt):
    """計算五個屬性，並逐段記下花費的分鐘數（給步驟說明用）。

    公車：走到站牌和等車是同時發生的，所以「到上車」的時間是 max(走到站的時間, 公車預估到站)。
    如果公車比你先到站（趕不上這班），就改等下一班（再加 BUS_HEADWAY 分鐘）。
    """
    T = C = Wd = N = 0
    R, yb, feasible, issues, few = 1.0, None, True, [], False
    mins, walked = [], 0.0  # walked：上一次搭車後累積的步行分鐘數
    slow, yb_x = WEATHER[rt.get("weather", "晴／多雲")]
    last_vehicle = None
    for s in alt["seg"]:
        if s["m"] != "walk":
            if last_vehicle and last_vehicle != s["m"]:
                N += 1  # 換交通工具（例如 YouBike 換捷運）算一次轉乘
            last_vehicle = s["m"]
        if s["m"] == "walk":
            t = s["d"] / WALK_SPEED * slow
            walked += t
            Wd += s["d"]
        elif s["m"] == "bus":
            eta = rt["eta"].get(s["id"], 5)
            missed = eta < walked
            board = eta + BUS_HEADWAY if missed else eta
            t = max(board - walked, 0) + s["t"]  # 只多算「到站後還要等」的時間
            s_note = {"eta": eta, "missed": missed, "wait": round(max(board - walked, 0))}
            rt.setdefault("bus_note", {})[s["id"]] = s_note
            C += BUS_FARE
            walked = 0
        elif s["m"] == "mrt":
            t = MRT_WAIT + s["t"]
            C += mrt_fare(s["dist"])
            N += s["n"]
            walked = 0
        else:  # YouBike：騎乘＋借還車 1 分鐘
            t = s["t"] * slow + 1
            C += yb_fare(s["t"])
            b, dk = rt["bikes"][s["from"]["id"]], rt["docks"][s["to"]["id"]]
            R *= y_score(b) * y_score(dk) * yb_x
            yb = (s["from"]["name"], s["to"]["name"], b, dk)
            few = few or 1 <= b <= 4 or 1 <= dk <= 4
            if b == 0:
                feasible = False
                issues.append(f"{s['from']['name']}目前沒有車可借")
            if dk == 0:
                feasible = False
                issues.append(f"{s['to']['name']}目前沒有空位可還")
            walked = 0
        T += t
        mins.append(t)
    return {"T": round(T), "C": C, "W": round(Wd), "N": N, "R": round(R, 2), "yb": yb,
            "few": few, "ok": feasible, "issues": issues, "mins": mins}


def normalize(rows):
    """成本型準則（越小越好）：s = 1 − (x − 最小值) / max(最大值 − 最小值, 有意義差距)。
    最好的一定是 1；差距不大時，最差的也不會被壓成 0。可靠度本來就在 0～1，直接使用。"""
    for k in ["T", "C", "W", "N"]:
        vals = [r[k] for r in rows]
        mx, mn = max(vals), min(vals)
        span = max(mx - mn, MIN_RANGE[k])
        for r in rows:
            r["s" + k] = 1 - (r[k] - mn) / span
    for r in rows:
        r["sR"] = r["R"]
    return rows


def rank_rows(rows, w):
    """SAW 加權加總；目前不可行的方案（沒車可借或沒位可還）一律排在可行方案之後。"""
    out = []
    for r in rows:
        contrib = [w[j] * r["s" + k] for j, (k, _) in enumerate(CRIT)]
        out.append({**r, "contrib": contrib, "score": sum(contrib)})
    return sorted(out, key=lambda r: (r["ok"], r["score"]), reverse=True)


def evaluate(alts, rt, w):
    rows = [{"i": i, "name": a["name"], **attributes(a, rt)} for i, a in enumerate(alts)]
    return rank_rows(normalize(rows), w)


def stability(rank, w):
    """權重敏感度分析：把最主要準則的權重從 0 調到 1（其他權重按原比例分配剩下的），
    找出推薦結果不變的權重區間，以及超出區間後會改推哪個方案。"""
    k = max(range(len(w)), key=lambda j: w[j])
    rest = sum(w) - w[k]
    top = rank[0]["name"]

    def winner(x):
        ww = [x if j == k else ((w[j] / rest) * (1 - x) if rest else (1 - x) / (len(w) - 1)) for j in range(len(w))]
        return rank_rows(rank, ww)[0]["name"]

    grid = [round(i / 100, 2) for i in range(101)]
    cur = min(range(101), key=lambda i: abs(grid[i] - w[k]))
    lo = hi = cur
    while lo > 0 and winner(grid[lo - 1]) == top:
        lo -= 1
    while hi < 100 and winner(grid[hi + 1]) == top:
        hi += 1
    below = winner(grid[lo - 1]) if lo > 0 else None
    above = winner(grid[hi + 1]) if hi < 100 else None
    return {"k": k, "lo": grid[lo], "hi": grid[hi], "below": below, "above": above}


# ---------- AHP 層級分析法（Saaty）：兩兩比較 → 權重 → 一致性檢驗 ----------
# 兩兩比較尺度：1 同等重要、3 稍重要、5 頗重要、7 極重要、9 絕對重要
AHP_SCALE = [9, 7, 5, 3, 1, 1 / 3, 1 / 5, 1 / 7, 1 / 9]   # 滑桿由左（前者重要）到右（後者重要）
AHP_WORD = {9: "絕對重要", 7: "極重要", 5: "頗重要", 3: "稍重要", 1: "同等重要"}
AHP_RI = {1: 0, 2: 0, 3: 0.58, 4: 0.90, 5: 1.12, 6: 1.24, 7: 1.32, 8: 1.41, 9: 1.45}  # Saaty 隨機指標
AHP_PAIRS = [(i, j) for i in range(len(CRIT)) for j in range(i + 1, len(CRIT))]      # 5 個準則共 10 題


def ahp_label(a, b, idx):
    v = AHP_SCALE[idx]
    if v == 1:
        return "同等重要"
    return f"{a} {AHP_WORD[v]}" if v > 1 else f"{b} {AHP_WORD[round(1 / v)]}"


def ahp_matrix(choices, n=len(CRIT)):
    """choices：{(i, j): 滑桿位置}，建立互為倒數的兩兩比較矩陣。"""
    m = [[1.0] * n for _ in range(n)]
    for (i, j), idx in choices.items():
        m[i][j] = AHP_SCALE[idx]
        m[j][i] = 1 / AHP_SCALE[idx]
    return m


def ahp_weights(m, iters=200):
    """特徵向量法（Saaty）：以冪次法求最大特徵值 λmax 對應的特徵向量當權重，
    再算一致性指標 CI = (λmax − n) / (n − 1) 與一致性比率 CR = CI / RI。"""
    n = len(m)
    w = [1 / n] * n
    for _ in range(iters):
        v = [sum(m[i][j] * w[j] for j in range(n)) for i in range(n)]
        s = sum(v)
        w = [x / s for x in v]
    mw = [sum(m[i][j] * w[j] for j in range(n)) for i in range(n)]
    lam = sum(mw[i] / w[i] for i in range(n)) / n
    ci = (lam - n) / (n - 1) if n > 1 else 0.0
    cr = ci / AHP_RI[n] if AHP_RI.get(n) else 0.0
    return w, max(lam, n), max(cr, 0.0)


def ahp_worst_pair(m, w):
    """找出和整體權重最矛盾的一題，並建議比較接近一致的答案（滑桿位置）。"""
    def gap(i, j):
        r = m[i][j] * w[j] / w[i]
        return max(r, 1 / r)
    i, j = max(AHP_PAIRS, key=lambda p: gap(*p))
    target = w[i] / w[j]
    idx = min(range(len(AHP_SCALE)), key=lambda k: abs(math.log(AHP_SCALE[k]) - math.log(target)))
    return i, j, idx


# ---------- 方案比較雷達圖、出發時間 ----------
RADAR_COLOR = ["#0f766e", "#f59e0b", "#6366f1"]


def radar_svg(rows, size=320):
    """把方案的五個標準化分數（越外圈越好）畫成雷達圖，回傳 SVG 字串。"""
    n, cx, cy, rad = len(CRIT), size / 2, size / 2 + 4, size / 2 - 52

    def pt(j, v):
        a = -math.pi / 2 + 2 * math.pi * j / n
        return cx + rad * v * math.cos(a), cy + rad * v * math.sin(a)

    out = [f'<svg viewBox="0 0 {size} {size + 8}" width="100%" style="max-width:{size + 60}px;display:block;margin:auto" '
           f'xmlns="http://www.w3.org/2000/svg" font-family="Noto Sans TC, sans-serif">']
    for lv in (0.25, 0.5, 0.75, 1):
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(j, lv) for j in range(n)))
        out.append(f'<polygon points="{poly}" fill="none" stroke="#e2e8f0" stroke-width="1"/>')
    for j, (_, name) in enumerate(CRIT):
        x, y = pt(j, 1)
        out.append(f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{x:.1f}" y2="{y:.1f}" stroke="#e2e8f0"/>')
        lx, ly = pt(j, 1.2)
        anchor = "middle" if abs(lx - cx) < 8 else ("start" if lx > cx else "end")
        out.append(f'<text x="{lx:.1f}" y="{ly + 5:.1f}" text-anchor="{anchor}" font-size="13" fill="#475569">{name}</text>')
    for r, color in zip(rows, RADAR_COLOR):
        vals = [min(max(r["s" + k], 0), 1) for k, _ in CRIT]
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(j, v) for j, v in enumerate(vals)))
        out.append(f'<polygon points="{poly}" fill="{color}" fill-opacity=".14" stroke="{color}" stroke-width="2.2"/>')
        for j, v in enumerate(vals):
            x, y = pt(j, v)
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}"/>')
    out.append("</svg>")
    return "".join(out)


def latest_departure(arrive, minutes):
    """想在 arrive（datetime）抵達、路程 minutes 分鐘：最晚出發時間。"""
    return arrive - timedelta(minutes=minutes)


# ---------- 情境比較 ----------
def scenario_compare(alts, rt, w):
    """同一組方案，換天氣、換偏好各算一次，回傳每個情境的推薦結果。"""
    def top(rt_, w_):
        r = evaluate(alts, dict(rt_), w_)
        return r[0]
    weather = [(wx, top({**rt, "weather": wx}, w)) for wx in WEATHER]
    prefs = [(name, top(rt, pw)) for name, pw in PRESET.items()]
    return weather, prefs


def phrase(k, a, b):
    """a 比 b 好的地方。"""
    if k == "T":
        return f"時間較短（{a['T']} 分鐘，比「{b['name']}」快 {b['T'] - a['T']} 分鐘）" if b and b["T"] > a["T"] else f"預估 {a['T']} 分鐘可到"
    if k == "C":
        if a["C"] == 0:
            return "完全免費"
        return f"費用較低（NT${a['C']}，比「{b['name']}」省 NT${b['C'] - a['C']}）" if b and b["C"] > a["C"] else f"費用 NT${a['C']}"
    if k == "W":
        return f"步行較少（{a['W']} 公尺，比「{b['name']}」少走 {b['W'] - a['W']} 公尺）" if b and b["W"] > a["W"] else f"步行 {a['W']} 公尺"
    if k == "N":
        if b and b["N"] > a["N"]:
            return "不需轉乘" if a["N"] == 0 else f"比「{b['name']}」少轉乘 {b['N'] - a['N']} 次"
        return "不需轉乘" if a["N"] == 0 else f"只需轉乘 {a['N']} 次"
    if a["yb"]:
        f, t, b_, d_ = a["yb"]
        return f"{f}目前有 {b_} 台車、{t}有 {d_} 個空位"
    return "不受 YouBike 車位影響"


def drawback(k, a, b):
    """a 比 b 差的地方（取捨）。"""
    if k == "T":
        return f"會比「{b['name']}」多花 {a['T'] - b['T']} 分鐘"
    if k == "C":
        return f"比「{b['name']}」貴 NT${a['C'] - b['C']}"
    if k == "W":
        return f"比「{b['name']}」多走 {a['W'] - b['W']} 公尺"
    if k == "N":
        return f"比「{b['name']}」多轉乘 {a['N'] - b['N']} 次"
    return "YouBike 車位比較緊，出發前再確認一次"


def explain(rank):
    """推薦理由：挑出推薦方案「贏第二名最多」的兩個準則（而不是單純貢獻最大的準則），
    再補一句最大的取捨；兩者分數很接近時直接提醒。"""
    ok = [r for r in rank if r["ok"]]
    if not ok:
        return "目前所有方案都有 YouBike 借不到車或還不了車的問題，以下排名僅供參考。"
    a = ok[0]
    b = ok[1] if len(ok) > 1 else None
    if b is None:
        top = sorted(range(5), key=lambda j: a["contrib"][j], reverse=True)[:2]
        return f"推薦「{a['name']}」：{'，而且'.join(phrase(CRIT[j][0], a, None) for j in top)}。它是目前唯一可行的方案。"
    gain = [a["contrib"][j] - b["contrib"][j] for j in range(5)]
    pros = [j for j in sorted(range(5), key=lambda j: gain[j], reverse=True) if gain[j] > 0.005][:2]
    if not pros:
        pros = sorted(range(5), key=lambda j: a["contrib"][j], reverse=True)[:2]
    text = "，而且".join(phrase(CRIT[j][0], a, b) for j in pros)
    worst = min(range(5), key=lambda j: gain[j])
    trade = f"；不過{drawback(CRIT[worst][0], a, b)}" if gain[worst] < -0.02 else ""
    close = "兩者分數很接近，可以依當下狀況二選一。" if a["score"] - b["score"] < CLOSE_CALL else ""
    return f"推薦「{a['name']}」：{text}{trade}。綜合分數 {a['score']:.2f}，第二名「{b['name']}」{b['score']:.2f}。{close}"


# =========================================================
# 4. 介面
# =========================================================
ICON = {"walk": "🚶", "bus": "🚌", "mrt": "🚇", "yb": "🚲"}

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;700&display=swap');
html, body, [class*="css"], .stMarkdown, .stText, button, input, label {font-family: "Noto Sans TC", "PingFang TC", "Microsoft JhengHei", sans-serif;}
/* 上方留白要大於 Streamlit 固定在頂端的工具列（約 3.75rem），標題才不會被蓋住 */
.block-container, [data-testid="stMainBlockContainer"] {padding-top: 4.75rem !important; max-width: 1280px;}
/* 頁首 */
.topbar {display: flex; align-items: center; gap: .9rem; margin: .2rem 0 .9rem; overflow: visible;}
.logo {width: 3rem; height: 3rem; border-radius: 14px; display: flex; align-items: center; justify-content: center;
       font-size: 1.6rem; background: linear-gradient(135deg, #14b8a6, #0e7490); box-shadow: 0 6px 16px rgba(14,116,144,.25);}
.topbar h1 {font-size: 1.7rem; font-weight: 700; margin: 0; padding: .1rem 0 0; color: #12312f; line-height: 1.35;}
.topbar .sub {color: #5b6670; font-size: .92rem; margin-top: .1rem;}
.badge {display: inline-block; font-size: .75rem; padding: .1rem .55rem; border-radius: 999px; margin-left: .35rem;
        background: #e6f4f1; color: #0f766e; font-weight: 500; vertical-align: middle;}
/* 卡片外框 */
[data-testid="stVerticalBlockBorderWrapper"] {border-radius: 14px !important; box-shadow: 0 1px 3px rgba(15,23,42,.06);}
/* 權重條 */
.wbar {display: flex; height: .55rem; border-radius: 999px; overflow: hidden; margin: .35rem 0 .3rem;}
.wlab {display: flex; flex-wrap: wrap; gap: .3rem .9rem; font-size: .82rem; color: #475569;}
.wlab i {display: inline-block; width: .6rem; height: .6rem; border-radius: 3px; margin-right: .3rem; vertical-align: baseline;}
.crbox {display: inline-block; padding: .2rem .7rem; border-radius: 8px; font-weight: 600; font-size: .9rem;}
/* 推薦卡 */
.hero {border-radius: 18px; padding: 1.25rem 1.5rem; color: #fff; position: relative; overflow: hidden;
       background: linear-gradient(120deg, #0f766e 0%, #155e75 100%); margin-bottom: .6rem;
       box-shadow: 0 10px 24px rgba(15,118,110,.22); display: flex; gap: 1.2rem; align-items: center;}
.hero::after {content: ""; position: absolute; right: -60px; top: -60px; width: 220px; height: 220px;
              border-radius: 50%; background: rgba(255,255,255,.07);}
.hero .main {flex: 1 1 auto; min-width: 0;}
.ring {flex: 0 0 auto; width: 92px; height: 92px; border-radius: 50%; display: flex; align-items: center; justify-content: center; z-index: 1;}
.ring div {width: 72px; height: 72px; border-radius: 50%; background: #115e59; display: flex; flex-direction: column;
           align-items: center; justify-content: center; font-weight: 700; font-size: 1.3rem; line-height: 1.1;}
.ring small {font-size: .65rem; font-weight: 400; opacity: .8;}
.hero.bad .ring div {background: #7c2d12;}
/* 指標卡 */
[data-testid="stMetric"] {background: #fff; border: 1px solid #e2e8f0; border-radius: 14px; padding: .7rem 1rem;
                          box-shadow: 0 1px 3px rgba(15,23,42,.05);}
[data-testid="stMetricLabel"] p {color: #5b6670; font-size: .85rem;}
/* 方案清單 */
[data-testid="stMain"] div[role="radiogroup"] > label {border: 1px solid #e2e8f0; border-radius: 12px; padding: .45rem .7rem; margin-bottom: .4rem;
                                background: #fff; width: 100%; transition: border-color .15s, box-shadow .15s;}
[data-testid="stMain"] div[role="radiogroup"] > label:hover {border-color: #5eead4;}
[data-testid="stMain"] div[role="radiogroup"] > label:has(input:checked) {border-color: #0f766e; box-shadow: 0 0 0 2px rgba(15,118,110,.15); background: #f0fdfa;}
/* 側欄 */
[data-testid="stSidebar"] {background: linear-gradient(180deg, #ecf7f5 0%, #f6f8f9 40%);}
[data-testid="stSidebar"] h2 {font-size: 1.05rem; color: #0f766e; margin-top: .4rem;}
[data-testid="stSidebar"] h3 {font-size: .95rem;}
.foot {text-align: center; color: #94a3b8; font-size: .8rem; margin-top: 1.5rem;}
@media (max-width: 640px) {.hero {flex-direction: column; align-items: flex-start;} .topbar h1 {font-size: 1.35rem;}
  .block-container, [data-testid="stMainBlockContainer"] {padding-top: 4.25rem !important;} .logo {width: 2.6rem; height: 2.6rem;}}
.hero .tag {font-size: .85rem; opacity: .85; letter-spacing: .05em;}
.hero .name {font-size: 1.9rem; font-weight: 700; line-height: 1.3;}
.hero .why {font-size: 1rem; margin-top: .35rem; line-height: 1.6;}
.hero.bad {background: linear-gradient(120deg, #9a3412 0%, #7c2d12 100%);}
.chips {margin-top: .5rem;}
.chip {display: inline-block; padding: .15rem .6rem; border-radius: 999px; font-size: .85rem;
       margin: .15rem .25rem .15rem 0; color: #fff; white-space: nowrap;}
.hero .chip {background: rgba(255,255,255,.18);}
.arrow {opacity: .6; margin-right: .25rem;}
.step {display: flex; gap: .7rem; align-items: flex-start; padding: .35rem 0;}
.dot {flex: 0 0 auto; width: 1.9rem; height: 1.9rem; border-radius: 50%; display: flex;
      align-items: center; justify-content: center; font-size: 1rem; color: #fff;}
.step .t {font-weight: 600;} .step .s {color: #5b6670; font-size: .88rem;}
.legend .chip {font-size: .8rem;}
</style>
""", unsafe_allow_html=True)


def chip(m, text, solid=True):
    style = f' style="background:{MODE[m][1]}"' if solid else ""
    return f'<span class="chip"{style}>{ICON[m]} {text}</span>'


def route_chips(alt, mins, solid=True):
    parts = [chip(s["m"], f"{round(t)} 分", solid) for s, t in zip(alt["seg"], mins) if round(t) > 0 or s["m"] != "walk"]
    return '<span class="arrow">→</span>'.join(parts)


CRIT_COLOR = ["#0f766e", "#f59e0b", "#3b82f6", "#a855f7", "#64748b"]   # 時間、費用、步行、轉乘、可靠度


def weight_bar(w):
    """把五個準則的權重畫成一條比例條，下面列出數值。"""
    bar = "".join(f'<div style="width:{x * 100:.1f}%;background:{CRIT_COLOR[j]}"></div>' for j, x in enumerate(w) if x > 0)
    lab = "".join(f'<span><i style="background:{CRIT_COLOR[j]}"></i>{n} {w[j]:.0%}</span>' for j, (_, n) in enumerate(CRIT))
    return f'<div class="wbar">{bar}</div><div class="wlab">{lab}</div>'


ss = st.session_state
names = list(PLACES)
MODES = [*PRESET, "自訂權重", "AHP 兩兩比較"]
if "o_sel" not in ss:
    # 網址可以帶起訖點和偏好（?o=政治大學&d=台北車站&mode=少走路），組員點開就是同一個情境
    qp = st.query_params
    qo, qd, qm = qp.get("o"), qp.get("d"), qp.get("mode")
    ok = qo in PLACES and qd in PLACES and qo != qd
    ss.o_sel, ss.d_sel = (qo, qd) if ok else ("台北車站", "台北101")
    ss.mode_sel = qm if qm in MODES else "最省時間"
    ss.bikes, ss.docks, ss.eta = {}, {}, {}
    ss.updated = datetime.now()
    ss.round = 0  # 模擬資料的批次：同一批次內數值固定，方便重現情境測試


def sim(sid, kind):
    """模擬資料：依站點代碼和批次產生固定的亂數，同一個情境每次打開都一樣。"""
    rng = random.Random(zlib.crc32(f"{sid}|{kind}|{ss.round}".encode()))
    return rng.randint(*{"bikes": (0, 18), "docks": (0, 15), "eta": (1, 14)}[kind])


def swap():
    ss.o_sel, ss.d_sel = ss.d_sel, ss.o_sel


st.markdown("""
<div class="topbar">
  <div class="logo">🚏</div>
  <div>
    <h1>智慧通勤決策支援系統<span class="badge">台北市</span><span class="badge">SAW＋AHP</span></h1>
    <div class="sub">比較步行、YouBike、捷運、公車和 YouBike 接捷運，依你的偏好和天氣排序，並說明推薦理由。</div>
  </div>
</div>""", unsafe_allow_html=True)

# ---- 起訖點＋偏好 ----
with st.container(border=True):
    c1, c2, c3 = st.columns([5, 1, 5], vertical_alignment="bottom")
    o = c1.selectbox("📍 起點", names, key="o_sel")
    c2.button("⇄", on_click=swap, width="stretch", help="起點與終點對調")
    d = c3.selectbox("🏁 終點", names, key="d_sel")
    mode = st.segmented_control("偏好模式", MODES, key="mode_sel") or "最省時間"
    if mode == "AHP 兩兩比較":
        st.caption("每一題比較兩個準則，滑桿往哪邊拉，代表那個準則對你比較重要（1 同等、3 稍重要、5 頗重要、7 極重要、9 絕對重要）。")
        choices = {}
        cols = st.columns(2)
        for n, (i, j) in enumerate(AHP_PAIRS):
            a, b = CRIT[i][1], CRIT[j][1]
            choices[(i, j)] = cols[n % 2].select_slider(
                f"{a} vs {b}", options=list(range(len(AHP_SCALE))), value=4,
                format_func=lambda k, a=a, b=b: ahp_label(a, b, k), key=f"ahp_{i}_{j}")
        mtx = ahp_matrix(choices)
        w, lam, cr = ahp_weights(mtx)
        if cr <= 0.1:
            st.success(f"一致性比率 CR = {cr:.3f}（≤ 0.1，前後回答一致，權重可以採用）")
        else:
            bi, bj, bidx = ahp_worst_pair(mtx, w)
            st.warning(f"一致性比率 CR = {cr:.3f}，超過 0.1，代表有幾題回答互相矛盾。"
                       f"最不一致的是「{CRIT[bi][1]} vs {CRIT[bj][1]}」，可以試著改成「{ahp_label(CRIT[bi][1], CRIT[bj][1], bidx)}」。"
                       "目前仍先用這組權重排序。")
    elif mode == "自訂權重":
        sc = st.columns(5)
        raw = [sc[j].slider(n, 0, 10, 2) for j, (_, n) in enumerate(CRIT)]
        w = [x / (sum(raw) or 1) for x in raw]
    else:
        w = PRESET[mode]
    st.markdown('<div style="font-size:.85rem;color:#5b6670;margin-top:.2rem">目前權重</div>' + weight_bar(w), unsafe_allow_html=True)
if o == d:
    st.warning("起點和終點相同，請選擇不同的地點。")
    st.stop()
st.query_params.update({"o": o, "d": d, "mode": mode})   # 網址跟著目前的選擇更新，可以直接複製分享

# ---- 側欄：即時資料 ----
with st.sidebar:
    st.header("天氣")
    cwa_key = secret("CWA_API_KEY")
    wx_src = st.radio("天氣來源", ["中央氣象署即時", "手動選擇"], index=0 if cwa_key else 1, disabled=not cwa_key, horizontal=True)
    weather = None
    if cwa_key and wx_src == "中央氣象署即時":
        try:
            obs = cwa_weather(cwa_key)
            weather = rain_level(obs["text"])
            if weather:
                st.success(f"{obs['station']}站 {obs['time'][11:16]} 觀測：{obs['text']}，{obs['temp']}°C → 以「{weather}」計算")
            else:
                st.warning("氣象站這次沒有天氣描述，請手動選擇。")
        except Exception as e:
            st.error(f"中央氣象署連線失敗，請手動選擇：{e}")
    if not cwa_key:
        st.caption("尚未設定中央氣象署授權碼，請手動選擇天氣。設定方式見 README。")
    if weather is None:
        weather = st.radio("目前天氣", list(WEATHER), horizontal=True, key="wx_sel")
    wf, yf = WEATHER[weather]
    if wf > 1:
        st.caption(f"下雨調整：步行和騎車時間 ×{wf:g}，YouBike 可靠度 ×{yf:g}。")

    st.header("即時資料")
    keys = tdx_keys()
    source = st.radio("YouBike 資料來源", ["TDX 即時資料", "模擬資料"], index=0 if keys else 1, disabled=not keys)
    if not keys:
        st.caption("尚未設定 TDX 金鑰，使用模擬資料。設定方式見 README。")
    stations, avail = [], {}
    if keys and source == "TDX 即時資料":
        try:
            stations, avail = tdx_stations(*keys), tdx_availability(*keys)
            st.success(f"已連上 TDX：台北市 {len(stations)} 個 YouBike 站（車位每 60 秒更新）")
        except Exception as e:
            st.error(f"TDX 連線失敗，改用模擬資料：{e}")
            stations, avail = [], {}

alts = generate(o, d, stations)

# 即時資料填入（TDX 或模擬）
for a in alts:
    for s in a["seg"]:
        if s["m"] == "yb":
            for st_, kind, idx in [(s["from"], "bikes", 0), (s["to"], "docks", 1)]:
                sid = st_["id"]
                if sid in avail:
                    ss[kind][sid] = avail[sid][idx]
                else:
                    ss[kind].setdefault(sid, sim(sid, kind))
        if s["m"] == "bus":
            ss.eta.setdefault(s["id"], sim(s["id"], "eta"))

with st.sidebar:
    b1, b2 = st.columns(2)
    if b1.button("🔄 重新抓取", width="stretch"):
        tdx_availability.clear()
        ss.bikes, ss.docks, ss.eta = {}, {}, {}
        ss.updated = datetime.now()
        ss.round += 1
        st.rerun()
    if b2.button("情境：起點沒車", width="stretch"):
        for a in alts:
            for s in a["seg"]:
                if s["m"] == "yb":
                    ss.bikes[s["from"]["id"]] = 0
        st.rerun()
    shown = set()  # 同一個站可能出現在好幾個方案裡（例如 YouBike 和 YouBike＋捷運），只列一次
    yb_inputs = [(st_, kind, label) for a in alts for s in a["seg"] if s["m"] == "yb"
                 for st_, kind, label in [(s["from"], "bikes", "可借車輛"), (s["to"], "docks", "可還空位")]]
    if yb_inputs:
        st.subheader("🚲 YouBike 站點")
    for st_, kind, label in yb_inputs:
        sid = st_["id"]
        if (kind, sid) in shown:
            continue
        shown.add((kind, sid))
        ss[kind][sid] = st.number_input(f"{st_['name']}｜{label}", 0, 80, int(ss[kind][sid]), key=f"{kind}_{sid}_{ss[kind][sid]}")
    for a in alts:
        for s in a["seg"]:
            if s["m"] == "bus":
                st.subheader("🚌 公車預估到站（分）")
                ss.eta[s["id"]] = st.number_input(f"{s['a']}", 0, 60, int(ss.eta[s["id"]]), key=f"eta_{s['id']}")
    st.caption(f"更新時間 {ss.updated:%H:%M:%S}")

rt = {"bikes": ss.bikes, "docks": ss.docks, "eta": ss.eta, "weather": weather}
rank = evaluate(alts, rt, w)
best = rank[0]
second = next((r for r in rank[1:] if r["ok"]), None)

# ---- 推薦卡片（先給結論）----
why = explain(rank)
st.markdown(f"""
<div class="hero{'' if best['ok'] else ' bad'}">
  <div class="main">
  <div class="tag">{o} → {d}｜{mode}｜{ {"晴／多雲": "☀️", "小雨": "🌦️", "大雨": "🌧️"}[weather]} {weather}</div>
  <div class="name">{'推薦：' if best['ok'] else '目前沒有可行方案：'}{best['name']}</div>
  <div class="chips">{route_chips(alts[best['i']], best['mins'], solid=False)}</div>
  <div class="why">{why}</div>
  </div>
  <div class="ring" style="background:conic-gradient(#5eead4 {best['score'] * 360:.0f}deg, rgba(255,255,255,.18) 0)">
    <div>{best['score']:.2f}<small>總分</small></div></div>
</div>""", unsafe_allow_html=True)

k1, k2, k3, k4 = st.columns(4)
dlt = (lambda k, unit: f"{best[k] - second[k]:+d} {unit}（vs {second['name']}）") if second and best["ok"] else (lambda k, unit: None)
k1.metric("時間", f"{best['T']} 分", dlt("T", "分"), delta_color="inverse")
k2.metric("費用", f"NT${best['C']}", dlt("C", "元"), delta_color="inverse")
k3.metric("步行", f"{best['W']} m", dlt("W", "m"), delta_color="inverse")
k4.metric("可靠度", f"{best['R']:.0%}", None)
st.write("")

bad = [r["name"] for r in rank if not r["ok"]]
low = [r["name"] for r in rank if r["ok"] and r["few"]]
if bad:
    st.warning("、".join(f"「{x}」" for x in bad) + " 目前借不到車或還不了車，已排到可行方案之後。")
if weather != "晴／多雲":
    st.info(f"目前{weather}：步行和騎車時間以 {wf:g} 倍估算、YouBike 可靠度 ×{yf:g}，所以少走路、不騎車的方案排名會往前。")
if low:
    st.info("、".join(f"「{x}」" for x in low) + " 的 YouBike 車位偏少（1～4），可靠度較低，分數已反映。")

# ---- 方案清單＋地圖 ----
left, right = st.columns([2, 3], gap="large")
with left:
    st.subheader("所有方案")
    labels = [f"{n + 1}. {r['name']}　{r['score']:.2f} 分{'　⭐ 推薦' if n == 0 and r['ok'] else ''}{'' if r['ok'] else '　⚠️ 目前不可行'}"
              for n, r in enumerate(rank)]
    caps = [f"{r['T']} 分鐘 · NT${r['C']} · 步行 {r['W']} m · 轉乘 {r['N']} 次" for r in rank]
    pick = st.radio("點選方案，地圖會加粗顯示", range(len(rank)), format_func=lambda n: labels[n], captions=caps, key=f"pick_{o}_{d}")
    sel = rank[pick]

    with st.container(border=True):
        st.markdown(f"**{sel['name']}：怎麼走**")
        html = []
        for s, t in zip(alts[sel["i"]]["seg"], sel["mins"]):
            mins = round(t)
            if s["m"] == "walk":
                if s["d"] == 0:
                    continue
                title, sub = f"步行 {s['d']} 公尺", f"約 {mins} 分"
            elif s["m"] == "bus":
                bn = rt["bus_note"][s["id"]]
                wait = f"趕不上 {bn['eta']} 分鐘後那班，改搭下一班" if bn["missed"] else f"{bn['eta']} 分鐘後到站"
                title, sub = f"公車 {s['a']} → {s['b']}", f"{wait}，到站後再等約 {bn['wait']} 分｜共 {mins} 分（路線為估算）"
            elif s["m"] == "mrt":
                lines = "、".join(LINE_NAME[x] for x in MRT[s["a"]][1])
                extra = f"，轉乘 {s['n']} 次" if s["n"] else ""
                title, sub = f"捷運 {s['a']} → {s['b']}", f"{lines}{extra}｜約 {mins} 分"
            else:
                b_, d_ = rt["bikes"][s["from"]["id"]], rt["docks"][s["to"]["id"]]
                title, sub = f"YouBike {s['from']['name']} → {s['to']['name']}", f"可借 {b_} 台、可還 {d_} 位｜約 {mins} 分"
            html.append(f'<div class="step"><div class="dot" style="background:{MODE[s["m"]][1]}">{ICON[s["m"]]}</div>'
                        f'<div><div class="t">{title}</div><div class="s">{sub}</div></div></div>')
        st.markdown("".join(html), unsafe_allow_html=True)
        if sel["issues"]:
            st.error("這個方案目前不可行：" + "、".join(sel["issues"]) + "。")
        if pick != 0:
            st.caption(f"和推薦方案「{best['name']}」相比：時間 {sel['T'] - best['T']:+d} 分鐘、費用 NT${sel['C'] - best['C']:+d}、步行 {sel['W'] - best['W']:+d} 公尺")
        ms = [s["m"] for s in alts[sel["i"]]["seg"]]
        tm = "transit" if ("bus" in ms or "mrt" in ms) else "bicycling" if "yb" in ms else "walking"
        po, pd_ = PLACES[o][0], PLACES[d][0]
        st.link_button("在 Google 地圖開啟", f"https://www.google.com/maps/dir/?api=1&origin={po[0]},{po[1]}&destination={pd_[0]},{pd_[1]}&travelmode={tm}", width="stretch")

with right:
    m = folium.Map(tiles="OpenStreetMap", control_scale=True)
    bounds = [PLACES[o][0], PLACES[d][0]]
    order = [r["i"] for r in rank if r["i"] != sel["i"]] + [sel["i"]]  # 選中的最後畫，疊在最上層
    for i in order:
        on = i == sel["i"]
        for s in alts[i]["seg"]:
            if len(s["pts"]) < 2:
                continue
            name, color = MODE[s["m"]]
            bounds += s["pts"]
            folium.PolyLine(
                s["pts"], color=color, weight=(7 if s["m"] != "walk" else 5) if on else 3,
                opacity=1 if on else 0.35, dash_array="2 10" if s["m"] == "walk" else None,
                tooltip=f"{alts[i]['name']}｜{name}",
            ).add_to(m)
    for s in alts[sel["i"]]["seg"]:  # 選中方案的站點資訊
        if s["m"] == "yb":
            for st_, kind, label in [(s["from"], "bikes", "可借"), (s["to"], "docks", "可還")]:
                folium.CircleMarker(st_["p"], radius=9, color="white", weight=2, fill=True, fill_color=MODE["yb"][1], fill_opacity=1,
                                    tooltip=f"YouBike {st_['name']}｜{label} {ss[kind][st_['id']]}").add_to(m)
        if s["m"] == "mrt":
            for name in (s["a"], s["b"]):
                folium.CircleMarker(MRT[name][0], radius=8, color=MODE["mrt"][1], weight=3, fill=True, fill_color="white", fill_opacity=1,
                                    tooltip=f"捷運{name}站").add_to(m)
    folium.Marker(PLACES[o][0], tooltip=f"起點：{o}", icon=folium.Icon(color="black", icon="play")).add_to(m)
    folium.Marker(PLACES[d][0], tooltip=f"終點：{d}", icon=folium.Icon(color="red", icon="flag")).add_to(m)
    m.fit_bounds([[min(p[0] for p in bounds), min(p[1] for p in bounds)], [max(p[0] for p in bounds), max(p[1] for p in bounds)]], padding=(30, 30))
    st_folium(m, height=520, use_container_width=True, returned_objects=[], key=f"map_{o}_{d}_{sel['i']}")
    st.markdown('<div class="legend">' + "".join(chip(k, MODE[k][0]) for k in MODE) +
                '<span style="color:#5b6670;font-size:.8rem">　步行為虛線，捷運以站與站直線連接。地圖 © OpenStreetMap 貢獻者</span></div>',
                unsafe_allow_html=True)

# ---- 方案比較雷達圖＋幾點要出門 ----
TPE = ZoneInfo("Asia/Taipei")
now_tpe = datetime.now(TPE).replace(second=0, microsecond=0, tzinfo=None)
if "arrive_t" not in ss:   # 預設：40 分鐘後，取到 5 分鐘
    t0 = now_tpe + timedelta(minutes=40)
    ss.arrive_t = (t0 + timedelta(minutes=(5 - t0.minute % 5) % 5)).time()
g1, g2 = st.columns([1, 1], gap="large")
with g1:
    with st.container(border=True):
        top3 = [r for r in rank if r["ok"]][:3] or rank[:3]
        st.markdown("**方案比較雷達圖**")
        st.caption("五個準則的標準化分數，越靠外圈越好（前三名）")
        st.markdown(radar_svg(top3), unsafe_allow_html=True)
        st.markdown('<div class="wlab" style="justify-content:center">' + "".join(
            f'<span><i style="background:{RADAR_COLOR[n]}"></i>{n + 1}. {r["name"]}</span>' for n, r in enumerate(top3)) + "</div>",
            unsafe_allow_html=True)
with g2:
    with st.container(border=True):
        st.markdown("**幾點要出門**")
        arrive_t = st.time_input("想幾點到", key="arrive_t", step=300)
        arrive = datetime.combine(now_tpe.date(), arrive_t)
        if arrive < now_tpe - timedelta(hours=1):   # 選的時間比現在早很多，當成明天
            arrive += timedelta(days=1)
        rows = []
        for r in rank:
            if not r["ok"]:
                continue
            dep = latest_departure(arrive, r["T"])
            left_min = int((dep - now_tpe).total_seconds() // 60)
            state = "來不及了" if left_min < 0 else ("現在就出門" if left_min <= 5 else f"還有 {left_min} 分鐘")
            rows.append({"方案": r["name"], "最晚出發": f"{dep:%H:%M}", "路程(分)": r["T"], "狀態": state})
        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
            first = rows[0]
            st.caption(f"現在 {now_tpe:%H:%M}（台北時間）。搭推薦的「{first['方案']}」最晚 {first['最晚出發']} 出門。"
                       "公車等車時間是用現在的預估到站時間算的，時間差越久越不準，建議多留幾分鐘。")
        else:
            st.info("目前沒有可行方案，無法推算出發時間。")

# ---- 情境比較 ----
with st.container(border=True):
    st.markdown("**情境比較：換個天氣或偏好，推薦會不會變？**")
    wx_rows, pref_rows = scenario_compare(alts, rt, w)
    tw, tp = st.tabs(["🌦️ 不同天氣", "⚖️ 不同偏好"])

    def scen_table(rows, now_key, label):
        df = pd.DataFrame([{label: ("▶ " if k == now_key else "") + k, "推薦": r["name"] if r["ok"] else "沒有可行方案",
                            "分數": round(r["score"], 2), "時間(分)": r["T"], "費用(NT$)": r["C"], "步行(m)": r["W"]}
                           for k, r in rows])
        st.dataframe(df, hide_index=True, width="stretch",
                     column_config={"分數": st.column_config.ProgressColumn("分數", min_value=0, max_value=1, format="%.2f")})
        picks = {r["name"] for _, r in rows}
        if len(picks) == 1:
            st.caption(f"每個情境都推薦「{rows[0][1]['name']}」，這組起訖點的推薦很穩定。▶ 是目前的設定。")
        else:
            diff = [f"{k}推「{r['name']}」" for k, r in rows if r["name"] != best["name"]]
            st.caption(f"目前推薦「{best['name']}」；" + "、".join(diff) + "。▶ 是目前的設定。")

    with tw:
        scen_table(wx_rows, weather, "天氣")
        st.caption(f"用目前的偏好（{mode}）比較；YouBike 車位和公車到站時間相同。")
    with tp:
        scen_table(pref_rows, mode if mode in PRESET else None, "偏好")
        st.caption(f"用目前的天氣（{weather}）比較三種預設偏好。")
    st.caption("🔗 網址已記住起點、終點和偏好模式，直接複製瀏覽器上的網址傳給組員，打開就是同一個情境。")

# ---- 分數怎麼算 ----
with st.expander("📊 分數怎麼算：各準則貢獻、推薦穩定度與完整數據"):
    names2 = [r["name"] for r in rank[:2]]
    contrib = pd.DataFrame({r["name"]: r["contrib"] for r in rank[:2]}, index=[n for _, n in CRIT])
    st.caption("各準則對分數的貢獻（權重 × 標準化分數）")
    st.bar_chart(contrib, horizontal=True, stack=False, height=240, color=["#0f766e", "#94a3b8"][:len(names2)])
    if best["ok"]:
        sa = stability(rank, w)
        cname = CRIT[sa["k"]][1]
        msg = f"**推薦穩定度：**「{cname}」的權重在 {sa['lo']:.2f}～{sa['hi']:.2f} 之間，推薦都是「{best['name']}」（目前 {w[sa['k']]:.2f}）。"
        if sa["below"]:
            msg += f"低於 {sa['lo']:.2f} 會改推「{sa['below']}」。"
        if sa["above"]:
            msg += f"高於 {sa['hi']:.2f} 會改推「{sa['above']}」。"
        st.markdown(msg + "（其他準則的權重按原比例分配剩下的部分）")
    table = pd.DataFrame([{
        "方案": r["name"], "分數": round(r["score"], 2), "時間(分)": r["T"], "費用(NT$)": r["C"],
        "步行(m)": r["W"], "轉乘": r["N"], "可靠度": r["R"], "可行": "✓" if r["ok"] else "✗"} for r in rank])
    st.dataframe(table, hide_index=True, width="stretch",
                 column_config={"分數": st.column_config.ProgressColumn("分數", min_value=0, max_value=1, format="%.2f")})
    st.caption(f"時間與費用為估算值：步行 {WALK_SPEED}、YouBike {BIKE_SPEED}、公車 {BUS_SPEED}、捷運 {MRT_SPEED} 公尺／分鐘；"
               f"捷運等車 {MRT_WAIT} 分鐘、每次轉乘加 {TRANSFER_MIN} 分鐘；公車趕不上時等下一班（{BUS_HEADWAY} 分鐘）；"
               f"YouBike 換捷運算一次轉乘，走到捷運站超過 {MIX_MIN_WALK} 公尺才產生混合方案。"
               "公車路線以道路距離估算，實際路線號碼需另查。")

st.markdown('<div class="foot">決策支援系統期末專題・第 20 組｜地圖 © OpenStreetMap 貢獻者｜資料：TDX、中央氣象署（未設定金鑰時為模擬）</div>',
            unsafe_allow_html=True)
