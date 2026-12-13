"""情境測試：pytest test_app.py（和 app.py 放同一個資料夾）"""
import itertools, sys
from streamlit.testing.v1 import AppTest
from pathlib import Path
APP = str(Path(__file__).with_name("app.py"))

def model():
    src = open(APP, encoding="utf-8").read()
    src = src[: src.index("# 4. 介面")]
    g = {"__name__": "model"}
    exec(compile(src, APP, "exec"), g)
    return g

M = model()

def test_normalize_small_gap_not_exaggerated():
    rows = [dict(T=20, C=25, W=400, N=0, R=1.0, ok=True), dict(T=22, C=15, W=400, N=0, R=1.0, ok=True)]
    M["normalize"](rows)
    assert rows[0]["sT"] == 1 and abs(rows[1]["sT"] - 0.8) < 1e-9   # 差 2 分鐘只扣 0.2
    assert rows[1]["sC"] == 1 and abs(rows[0]["sC"] - (1 - 10 / 15)) < 1e-9

def test_bus_wait_not_double_counted_and_missed_bus():
    alt = {"seg": [{"m": "walk", "d": 240}, {"m": "bus", "id": "x", "t": 10}, {"m": "walk", "d": 0}]}
    rt = {"eta": {"x": 8}, "bikes": {}, "docks": {}}
    a = M["attributes"](alt, rt)
    assert a["T"] == 18            # 走 3 分到站，公車 8 分到：共 8 + 10
    rt = {"eta": {"x": 2}, "bikes": {}, "docks": {}}
    a = M["attributes"](alt, rt)
    assert rt["bus_note"]["x"]["missed"] and a["T"] == 3 + 9 + 10   # 趕不上，等下一班

def test_no_bike_is_infeasible_and_ranked_last():
    yb = {"m": "yb", "t": 10, "from": {"id": "a", "name": "A站"}, "to": {"id": "b", "name": "B站"}}
    alts = [{"name": "YouBike", "seg": [yb]}, {"name": "捷運", "seg": [{"m": "mrt", "dist": 4000, "n": 0, "t": 30}]}]
    rank = M["evaluate"](alts, {"bikes": {"a": 0}, "docks": {"b": 9}, "eta": {}}, M["PRESET"]["最省時間"])
    assert rank[0]["name"] == "捷運" and not rank[1]["ok"]
    assert "捷運" in M["explain"](rank)

def test_explanation_uses_advantage_over_runner_up():
    a = dict(name="A", T=20, C=25, W=400, N=0, R=1.0, ok=True, yb=None)
    b = dict(name="B", T=30, C=15, W=400, N=0, R=1.0, ok=True, yb=None)
    rank = M["rank_rows"](M["normalize"]([a, b]), M["PRESET"]["最省時間"])
    text = M["explain"](rank)
    assert "快 10 分鐘" in text and "不需轉乘" not in text and "貴 NT$10" in text

def test_stability_range_contains_current_weight():
    a = dict(name="A", T=20, C=25, W=400, N=0, R=1.0, ok=True, yb=None)
    b = dict(name="B", T=30, C=15, W=400, N=0, R=1.0, ok=True, yb=None)
    w = M["PRESET"]["最省時間"]
    rank = M["rank_rows"](M["normalize"]([a, b]), w)
    sa = M["stability"](rank, w)
    assert sa["lo"] <= 0.5 <= sa["hi"] and sa["below"] == "B"

def test_rain_level_and_parse_cwa():
    f = M["rain_level"]
    assert f("晴") == "晴／多雲" and f("多雲") == "晴／多雲"
    assert f("陰有雨") == "小雨" and f("陰有陣雨") == "小雨"
    assert f("有雷雨") == "大雨" and f("-99") is None and f(None) is None
    sample = {"success": "true", "records": {"Station": [{"StationName": "臺北", "StationId": "466920",
              "ObsTime": {"DateTime": "2026-12-11T16:00:00+08:00"},
              "WeatherElement": {"Weather": "陰有雨", "AirTemperature": 17.8}}]}}
    obs = M["parse_cwa"](sample)
    assert obs["text"] == "陰有雨" and obs["temp"] == 17.8 and obs["time"][11:16] == "16:00"

def test_rain_lowers_walking_and_youbike_scores():
    yb = {"m": "yb", "t": 8, "from": {"id": "a", "name": "A站"}, "to": {"id": "b", "name": "B站"}}
    alts = [{"name": "步行", "seg": [{"m": "walk", "d": 1500}]},
            {"name": "YouBike", "seg": [{"m": "walk", "d": 300}, yb, {"m": "walk", "d": 200}]},
            {"name": "捷運", "seg": [{"m": "walk", "d": 250}, {"m": "mrt", "dist": 3000, "n": 0, "t": 9}, {"m": "walk", "d": 250}]}]
    w = M["PRESET"]["少走路"]
    def go(wx):
        return {r["name"]: r for r in M["evaluate"](alts, {"bikes": {"a": 9}, "docks": {"b": 9}, "eta": {}, "weather": wx}, w)}
    sun, rain = go("晴／多雲"), go("大雨")
    assert rain["步行"]["T"] > sun["步行"]["T"] and rain["步行"]["score"] < sun["步行"]["score"]   # 下雨，步行變慢、分數下降
    assert rain["YouBike"]["R"] < sun["YouBike"]["R"] == 1.0         # 下雨，YouBike 可靠度下降
    assert rain["捷運"]["R"] == 1.0 and rain["步行"]["W"] == 1500   # 步行距離仍顯示實際距離
    assert rain["YouBike"]["score"] < sun["YouBike"]["score"]
    top = lambda d: max(d.values(), key=lambda r: r["score"])["name"]
    assert top(sun) == "YouBike" and top(rain) == "捷運"            # 大雨時推薦改成捷運

def test_scenario_compare():
    yb = {"m": "yb", "t": 8, "from": {"id": "a", "name": "A站"}, "to": {"id": "b", "name": "B站"}}
    alts = [{"name": "步行", "seg": [{"m": "walk", "d": 1500}]},
            {"name": "YouBike", "seg": [{"m": "walk", "d": 300}, yb, {"m": "walk", "d": 200}]},
            {"name": "捷運", "seg": [{"m": "walk", "d": 250}, {"m": "mrt", "dist": 3000, "n": 0, "t": 9}, {"m": "walk", "d": 250}]}]
    rt = {"bikes": {"a": 9}, "docks": {"b": 9}, "eta": {}, "weather": "晴／多雲"}
    wx, prefs = M["scenario_compare"](alts, rt, M["PRESET"]["少走路"])
    got = {k: r["name"] for k, r in wx}
    assert list(got) == list(M["WEATHER"]) and got["晴／多雲"] == "YouBike" and got["大雨"] == "捷運"
    assert [k for k, _ in prefs] == list(M["PRESET"]) and rt["weather"] == "晴／多雲"   # 不會改到原本的設定

def test_mixed_routes():
    alts = {a["name"]: a for a in M["generate"]("政治大學", "台北車站", [])}
    assert "YouBike＋捷運" in alts and "捷運" in alts
    mix = alts["YouBike＋捷運"]
    assert [s["m"] for s in mix["seg"]] == ["walk", "yb", "walk", "mrt", "walk"]
    rt = {"bikes": {}, "docks": {}, "eta": {}}
    for s in mix["seg"]:
        if s["m"] == "yb":
            rt["bikes"][s["from"]["id"]] = 9; rt["docks"][s["to"]["id"]] = 9
    a_mix, a_mrt = M["attributes"](mix, rt), M["attributes"](alts["捷運"], rt)
    assert a_mix["N"] == a_mrt["N"] + 1          # YouBike 換捷運算一次轉乘
    assert a_mix["W"] < a_mrt["W"]               # 混合方案少走路
    assert a_mix["C"] == a_mrt["C"] + 5          # 多付 YouBike 5 元
    # 起點就在捷運站旁：不產生混合方案
    names = [a["name"] for a in M["generate"]("台北車站", "台北101", [])]
    assert not any("＋" in n for n in names)

def test_ahp_consistent_matrix_recovers_weights():
    true = [0.4, 0.1, 0.2, 0.2, 0.1]
    m = [[true[i] / true[j] for j in range(5)] for i in range(5)]
    w, lam, cr = M["ahp_weights"](m)
    assert all(abs(a - b) < 1e-6 for a, b in zip(w, true))
    assert abs(lam - 5) < 1e-6 and cr < 1e-6

def test_ahp_equal_and_inconsistent():
    eq = M["ahp_matrix"]({p: 4 for p in M["AHP_PAIRS"]})      # 全部「同等重要」
    w, _, cr = M["ahp_weights"](eq)
    assert all(abs(x - 0.2) < 1e-9 for x in w) and cr < 1e-9
    ch = {p: 4 for p in M["AHP_PAIRS"]}
    ch[(0, 1)] = 0; ch[(1, 2)] = 0; ch[(0, 2)] = 8              # 時間>費用>步行，卻又步行>時間
    m = M["ahp_matrix"](ch)
    w, _, cr = M["ahp_weights"](m)
    assert cr > 0.1 and abs(sum(w) - 1) < 1e-9
    i, j, idx = M["ahp_worst_pair"](m, w)
    assert (i, j) in [(0, 1), (1, 2), (0, 2)]
    assert M["ahp_label"]("時間", "費用", 0) == "時間 絕對重要" and M["ahp_label"]("時間", "費用", 8) == "費用 絕對重要"

def test_radar_and_departure():
    rows = [dict(sT=1, sC=0.5, sW=0.2, sN=1, sR=0.9), dict(sT=0.3, sC=1, sW=1, sN=0, sR=1.2)]
    svg = M["radar_svg"](rows)
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert svg.count('fill-opacity=".14"') == 2            # 每個方案一個多邊形
    assert all(name in svg for _, name in M["CRIT"])       # 五個準則名稱都有標
    from datetime import datetime
    dep = M["latest_departure"](datetime(2026, 12, 14, 9, 0), 35)
    assert (dep.hour, dep.minute) == (8, 25)
    dep = M["latest_departure"](datetime(2026, 12, 14, 0, 10), 25)   # 跨過午夜
    assert (dep.day, dep.hour, dep.minute) == (13, 23, 45)

def run(o=None, d=None, mode=None, press=None, wx=None):
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    if o:
        at.selectbox(key="o_sel").set_value(o); at.selectbox(key="d_sel").set_value(d); at.run()
    if mode:
        at.button_group(key="mode_sel").set_value(mode); at.run()
    if wx:
        at.radio(key="wx_sel").set_value(wx); at.run()
    if press:
        next(b for b in at.sidebar.button if b.label == press).click(); at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at

def test_app_default_and_modes():
    for mode in ["最省時間", "最省錢", "少走路", "自訂權重", "AHP 兩兩比較"]:
        at = run(mode=mode)
        hero = [m.value for m in at.markdown if 'class="hero' in m.value]
        assert hero and "推薦「" in hero[0]

def test_app_ahp_mode():
    at = run(o="政治大學", d="台北車站", mode="AHP 兩兩比較")
    assert any("CR = 0.000" in s.value for s in at.success)        # 預設全部同等重要
    at.select_slider(key="ahp_0_2").set_value(3).run()            # 時間 稍重要（vs 步行），仍一致
    assert not at.exception and at.success
    at.select_slider(key="ahp_0_1").set_value(0)                  # 時間 > 費用
    at.select_slider(key="ahp_1_2").set_value(0)                  # 費用 > 步行
    at.select_slider(key="ahp_0_2").set_value(8).run()            # 步行 > 時間：前後矛盾
    assert not at.exception
    assert at.warning and any("CR =" in x.value and "最不一致" in x.value for x in at.warning)
    hero = [m.value for m in at.markdown if 'class="hero' in m.value]
    assert hero and "推薦「" in hero[0]

def test_app_radar_and_departure():
    from datetime import time
    at = run(o="政治大學", d="台北車站")
    assert any("<svg" in m.value for m in at.markdown)
    at.time_input(key="arrive_t").set_value(time(23, 55)).run()
    assert not at.exception
    df = next(d.value for d in at.dataframe if "最晚出發" in d.value.columns)
    hero = [m.value for m in at.markdown if 'class="hero' in m.value][0]
    assert len(df) >= 1 and df.iloc[0]["方案"] in hero    # 第一列就是推薦方案
    t = df.iloc[0]["路程(分)"]
    h, m_ = map(int, df.iloc[0]["最晚出發"].split(":"))
    assert (23 * 60 + 55 - t) % (24 * 60) == h * 60 + m_

def test_app_scenario_tabs_and_share_url():
    at = AppTest.from_file(APP, default_timeout=60)
    at.query_params["o"] = "政治大學"; at.query_params["d"] = "台北車站"; at.query_params["mode"] = "少走路"
    at.run()
    assert not at.exception
    assert at.selectbox(key="o_sel").value == "政治大學" and at.selectbox(key="d_sel").value == "台北車站"
    assert at.button_group(key="mode_sel").value == "少走路"
    assert len(at.tabs) >= 2 and any("情境比較" in m.value for m in at.markdown)
    tables = [d.value for d in at.dataframe]
    assert any("天氣" in t.columns for t in tables) and any("偏好" in t.columns for t in tables)
    at.selectbox(key="d_sel").set_value("臺灣大學").run()
    assert at.query_params["d"] in ("臺灣大學", ["臺灣大學"])

def test_app_bad_url_falls_back():
    at = AppTest.from_file(APP, default_timeout=60)
    at.query_params["o"] = "不存在"; at.query_params["mode"] = "亂寫"
    at.run()
    assert not at.exception and at.selectbox(key="o_sel").value == "台北車站"

def test_app_no_bike_scenario():
    at = run(o="臺灣師範大學", d="臺灣大學", press="情境：起點沒車")
    df = next(d.value for d in at.dataframe if "可行" in d.value.columns)
    assert (df[df["方案"] == "YouBike"]["可行"] == "✗").all()
    assert df.iloc[0]["方案"] != "YouBike"

def test_app_rain_and_mixed():
    at = run(o="政治大學", d="臺灣科技大學", wx="大雨", press="情境：起點沒車")
    hero = [m.value for m in at.markdown if 'class="hero' in m.value][0]
    assert "🌧️ 大雨" in hero
    labels = [str(o) for o in at.radio(key="pick_政治大學_臺灣科技大學").options]
    assert any("YouBike＋捷運" in x for x in labels)

def test_app_many_pairs():
    names = ["台北車站", "台北101", "臺灣大學", "臺灣師範大學", "大安森林公園", "捷運科技大樓站", "士林夜市", "政治大學", "臺北醫學大學"]
    for o, d in itertools.permutations(names, 2):
        run(o=o, d=d)
