"""海線約打・運動揪團｜整合程式：定位、OSM 點選、直線距離、搜尋/額滿過濾、名單檢視與 Nominatim 反查。"""
from datetime import date, time
import math
import os
import threading
from time import monotonic, sleep
from urllib.parse import quote_plus

import folium
import requests
import streamlit as st
from streamlit_folium import st_folium
from streamlit_geolocation import streamlit_geolocation

st.set_page_config(page_title="海線約打・運動揪團", page_icon="🏀", layout="wide")

CATEGORIES = ["籃球鬥牛", "羽球零打", "排球Play", "夜跑重訓"]
MAP_START = [24.2275, 120.5810]
NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
NOMINATIM_USER_AGENT = "ShaluSportsGatheringApp/1.0 (Streamlit Educational Project)"
_NOMINATIM_LOCK = threading.Lock()
_LAST_NOMINATIM_TS = 0.0

DEMO = [
    {
        "id": "D001", "title": "下課三對三籃球鬥牛", "category": "籃球鬥牛",
        "date": "2026-12-20", "time": "17:30", "place": "靜宜室外籃球場",
        "address": "台中市沙鹿區台灣大道七段200號", "lat": 24.2272, "lng": 120.5815,
        "capacity": 6, "joined": 3, "host": "Mamba24",
    },
    {
        "id": "D002", "title": "週四晚間羽球雙打零打", "category": "羽球零打",
        "date": "2026-12-21", "time": "19:00", "place": "沙鹿羽球館",
        "address": "台中市沙鹿區鎮南路附近", "lat": 24.2345, "lng": 120.5630,
        "capacity": 3, "joined": 3, "host": "小羽",
    },
]
DEMO_JOINS = [
    {"eventId": "D001", "name": "Mamba24"},
    {"eventId": "D001", "name": "阿豪"},
    {"eventId": "D001", "name": "阿凱"},
    {"eventId": "D002", "name": "小羽"},
    {"eventId": "D002", "name": "大衛"},
    {"eventId": "D002", "name": "小晴"},
]


def secret(name):
    try:
        return str(st.secrets.get(name, "")).strip()
    except Exception:
        return os.getenv(name, "").strip()


URL, TOKEN = secret("GAS_WEB_APP_URL"), secret("GAS_API_TOKEN")
if "demo_events" not in st.session_state:
    st.session_state.demo_events = [dict(item) for item in DEMO]
if "demo_joins" not in st.session_state:
    st.session_state.demo_joins = [dict(item) for item in DEMO_JOINS]
for key, value in {
    "pick_lat": MAP_START[0], "pick_lng": MAP_START[1], "picked": False,
    "handled_click": None, "map_center": MAP_START[:], "map_zoom": 15, "map_key_id": 0,
    "place": "", "address": "", "origin_lat": None, "origin_lng": None,
    "geocode_notice": "",
}.items():
    if key not in st.session_state:
        st.session_state[key] = value

if st.session_state.pop("clear_location_inputs", False):
    st.session_state.place = ""
    st.session_state.address = ""
    st.session_state.geocode_notice = ""


def request_api(endpoint, token, payload):
    response = requests.post(endpoint, json={**payload, "token": token}, timeout=20)
    response.raise_for_status()
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("GAS 回傳的不是 JSON，請檢查部署存取權與 /exec 網址") from exc
    if data.get("status") != "ok":
        raise RuntimeError(data.get("message", "GAS 回傳錯誤"))
    return data


def gas_post(payload):
    return request_api(URL, TOKEN, payload)


@st.cache_data(ttl=20)
def fetch_events(endpoint, token):
    return request_api(endpoint, token, {"action": "listEvents"}).get("events", [])


@st.cache_data(ttl=20)
def fetch_joins(endpoint, token):
    return request_api(endpoint, token, {"action": "listJoins"}).get("joins", [])


def get_events():
    if URL:
        if not TOKEN:
            raise RuntimeError("請設定 GAS_API_TOKEN")
        return fetch_events(URL, TOKEN)
    return st.session_state.demo_events


def get_joins():
    if URL:
        if not TOKEN:
            raise RuntimeError("請設定 GAS_API_TOKEN")
        return fetch_joins(URL, TOKEN)
    return st.session_state.demo_joins


@st.cache_data(ttl=3600, show_spinner=False)
def reverse_geocode(lat, lng):
    """串接 OpenStreetMap Nominatim 反向地理編碼（遵守每秒最多 1 次請求與 User-Agent 規範）。"""
    global _LAST_NOMINATIM_TS
    with _NOMINATIM_LOCK:
        elapsed = monotonic() - _LAST_NOMINATIM_TS
        if elapsed < 1.05:
            sleep(1.05 - elapsed)
        try:
            response = requests.get(
                NOMINATIM_URL,
                params={
                    "format": "jsonv2",
                    "lat": f"{lat:.6f}",
                    "lon": f"{lng:.6f}",
                    "zoom": 18,
                    "addressdetails": 1,
                    "accept-language": "zh-TW",
                },
                headers={"User-Agent": NOMINATIM_USER_AGENT},
                timeout=10,
            )
            response.raise_for_status()
            data = response.json()
        finally:
            _LAST_NOMINATIM_TS = monotonic()

    if not isinstance(data, dict) or data.get("error"):
        return "", ""

    addr = data.get("address") or {}
    place = str(
        data.get("name")
        or addr.get("amenity")
        or addr.get("leisure")
        or addr.get("sport")
        or addr.get("building")
        or addr.get("shop")
        or addr.get("road")
        or addr.get("suburb")
        or ""
    ).strip()

    city = addr.get("city") or addr.get("county") or ""
    district = addr.get("city_district") or addr.get("town") or addr.get("district") or ""
    road = addr.get("road") or addr.get("pedestrian") or addr.get("footway") or ""
    house_number = str(addr.get("house_number") or "").strip()
    if house_number and house_number.isdigit():
        house_number = f"{house_number}號"

    if city or district or road:
        address = f"{city}{district}{road}{house_number}".strip()
    else:
        address = str(data.get("display_name") or "").strip()
    return place, address


def distance_km(lat1, lng1, lat2, lng2):
    """Haversine 公式：兩點間地表直線距離，非道路里程。"""
    earth_km = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    value = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * earth_km * math.asin(math.sqrt(value))


def show_flash_message():
    message = st.session_state.pop("success_message", None)
    if message:
        st.success(message)


st.title("🏀 海線約打・運動揪團")
st.caption("靜宜與沙鹿周邊運動揪團平台：瀏覽器定位、OpenStreetMap 點選與地標自動反查、直線距離計算、名單檢視與額滿篩選。")
st.info("GAS 試算表雲端資料" if URL else "示範資料模式（只存在目前程式執行記憶體）")
show_flash_message()

with st.sidebar:
    st.header("我的位置")
    mode = st.radio("選擇出發位置", ["瀏覽器目前位置", "手動輸入座標"])
    origin_lat = origin_lng = None
    if mode == "瀏覽器目前位置":
        position = streamlit_geolocation()
        if position and position.get("latitude") is not None and position.get("longitude") is not None:
            st.session_state.origin_lat = float(position["latitude"])
            st.session_state.origin_lng = float(position["longitude"])
        origin_lat, origin_lng = st.session_state.origin_lat, st.session_state.origin_lng
        if origin_lat is not None:
            st.success("已取得目前位置（切換模式後仍保留）")
        else:
            st.caption("按定位按鈕並允許瀏覽器存取位置；也可改用手動輸入。")
    else:
        origin_lat = st.number_input("緯度", min_value=-90.0, max_value=90.0, value=MAP_START[0], format="%.5f")
        origin_lng = st.number_input("經度", min_value=-180.0, max_value=180.0, value=MAP_START[1], format="%.5f")
    category_filter = st.selectbox("活動類別", ["全部"] + CATEGORIES)
    max_km = st.slider("距離範圍（直線）公里", 1, 50, 20)
    include_unknown = st.checkbox("顯示無法計算距離的活動", value=True)
    st.caption("無法計算距離時，可能是尚未允許定位或活動沒有座標。出發位置不寫入試算表。")

left, right = st.columns([1.4, 1])
with left:
    st.header("活動清單")
    keyword = st.text_input("活動名稱／地標關鍵字搜尋", placeholder="輸入關鍵字，例如：籃球、羽球、靜宜")
    hide_full = st.checkbox("隱藏已額滿活動", value=False)
    keyword_clean = keyword.strip().casefold()

    try:
        events = get_events()
    except Exception as exc:
        st.error(f"讀取活動失敗：{exc}")
        events = []

    joins_by_event = {}
    joins_error = ""
    try:
        for row in get_joins():
            eid = str(row.get("eventId", ""))
            member_name = str(row.get("name", "")).strip()
            if eid and member_name:
                joins_by_event.setdefault(eid, []).append(member_name)
    except Exception as exc:
        joins_error = str(exc)

    shown = []
    for item in events:
        lat, lng = item.get("lat"), item.get("lng")
        try:
            item["distance"] = (
                distance_km(origin_lat, origin_lng, float(lat), float(lng))
                if origin_lat is not None and origin_lng is not None and lat is not None and lng is not None
                else None
            )
        except (TypeError, ValueError):
            item["distance"] = None

        if category_filter != "全部" and item.get("category") != category_filter:
            continue

        if keyword_clean:
            title_text = str(item.get("title", "")).casefold()
            place_text = str(item.get("place", "")).casefold()
            if keyword_clean not in title_text and keyword_clean not in place_text:
                continue

        joined_count = int(item.get("joined", 0) or 0)
        capacity_count = int(item.get("capacity", 0) or 0)
        if hide_full and capacity_count > 0 and joined_count >= capacity_count:
            continue

        if item["distance"] is None:
            if include_unknown:
                shown.append(item)
        elif item["distance"] <= max_km:
            shown.append(item)

    shown.sort(key=lambda item: item["distance"] if item["distance"] is not None else math.inf)
    if not shown:
        st.info("目前條件下沒有符合的運動揪團。")

    for item in shown:
        joined_count = int(item.get("joined", 0) or 0)
        capacity_count = int(item.get("capacity", 0) or 0)
        is_full = capacity_count > 0 and joined_count >= capacity_count
        status_tag = "（已額滿）" if is_full else ""
        members = joins_by_event.get(str(item.get("id", "")), [])

        with st.container(border=True):
            st.subheader(item.get("title", "未命名活動"))
            st.write(f"{item.get('category', '')}｜{item.get('date', '')} {item.get('time', '')}")
            st.write(f"📍 {item.get('place', '')}｜{item.get('address', '')}")
            st.write(f"主揪：{item.get('host', '')} 名額：{joined_count} / {capacity_count}{status_tag}")

            with st.expander(f"查看已報名成員（{len(members) if not joins_error else joined_count} 人）"):
                if joins_error:
                    st.warning(f"無法載入名單（請確認 GAS 已更新並建立新版本部署）：{joins_error}")
                elif members:
                    host_name = str(item.get("host", "")).strip()
                    lines = []
                    for idx, member in enumerate(members, start=1):
                        role_tag = "（主揪）" if idx == 1 and member == host_name else ""
                        lines.append(f"{idx}. {member}{role_tag}")
                    st.markdown("\n".join(lines))
                else:
                    st.caption("目前尚無報名紀錄。")

            dist = item.get("distance")
            st.metric("直線距離", f"{dist:.1f} 公里" if dist is not None else "尚無座標或尚未定位")
            destination = f"{item.get('lat')},{item.get('lng')}" if item.get("lat") is not None else item.get("address", "")
            if origin_lat is not None:
                url = f"https://www.google.com/maps/dir/?api=1&origin={quote_plus(f'{origin_lat},{origin_lng}')}&destination={quote_plus(str(destination))}"
            else:
                url = f"https://www.google.com/maps/search/?api=1&query={quote_plus(str(destination))}"
            st.link_button("開啟 Google Maps 導航（網址連結）", url)
            with st.form(f"join_{item.get('id')}"):
                name = st.text_input("報名暱稱", key=f"name_{item.get('id')}", disabled=is_full)
                join = st.form_submit_button("已額滿" if is_full else "報名", disabled=is_full)
            if join:
                try:
                    if URL:
                        gas_post({"action": "joinEvent", "eventId": item["id"], "name": name})
                        fetch_events.clear()
                        fetch_joins.clear()
                    else:
                        target = next(row for row in st.session_state.demo_events if row["id"] == item["id"])
                        if not name.strip():
                            raise ValueError("請填報名暱稱")
                        already_joined = any(
                            row["eventId"] == item["id"] and row["name"].casefold() == name.strip().casefold()
                            for row in st.session_state.demo_joins
                        )
                        if already_joined:
                            raise ValueError("這個暱稱已報名（主揪也已占用一個名額）")
                        if target["joined"] >= target["capacity"]:
                            raise ValueError("活動已額滿")
                        target["joined"] += 1
                        st.session_state.demo_joins.append({"eventId": item["id"], "name": name.strip()})
                    st.session_state.success_message = "報名完成"
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

with right:
    st.header("在地圖選活動地點")
    st.caption("地圖初始顯示靜宜大學體育場館周邊；點地圖選點後會自動查詢建議地標與地址。資料來源：© OpenStreetMap contributors（Nominatim）。")
    map_obj = folium.Map(location=st.session_state.map_center, zoom_start=st.session_state.map_zoom, tiles="OpenStreetMap", control_scale=True)
    if st.session_state.picked:
        selected = [float(st.session_state.pick_lat), float(st.session_state.pick_lng)]
        folium.Marker(selected, tooltip="目前選取的活動位置").add_to(map_obj)
    map_key = f"place_picker_{st.session_state.map_key_id}"
    result = st_folium(map_obj, height=330, width=None, key=map_key, returned_objects=["last_clicked", "bounds", "zoom"])
    if result:
        bounds = result.get("bounds") or {}
        southwest, northeast = bounds.get("_southWest"), bounds.get("_northEast")
        if southwest and northeast:
            try:
                st.session_state.map_center = [
                    (float(southwest["lat"]) + float(northeast["lat"])) / 2,
                    (float(southwest["lng"]) + float(northeast["lng"])) / 2,
                ]
            except (KeyError, TypeError, ValueError):
                pass
        zoom = result.get("zoom")
        if isinstance(zoom, (int, float)):
            st.session_state.map_zoom = int(zoom)
        click = result.get("last_clicked")
        if click and click.get("lat") is not None and click.get("lng") is not None:
            new_click = (round(float(click["lat"]), 7), round(float(click["lng"]), 7))
            if new_click != st.session_state.handled_click:
                st.session_state.handled_click = new_click
                st.session_state.pick_lat, st.session_state.pick_lng = new_click
                st.session_state.picked = True
                try:
                    suggested_place, suggested_address = reverse_geocode(round(new_click[0], 5), round(new_click[1], 5))
                    if suggested_place:
                        st.session_state.place = suggested_place
                    if suggested_address:
                        st.session_state.address = suggested_address
                    if suggested_place or suggested_address:
                        st.session_state.geocode_notice = "已透過 OpenStreetMap Nominatim 自動帶入建議地標與地址（可自行修改）。"
                    else:
                        st.session_state.geocode_notice = "已取得座標，但此處查無地標資料，請手動輸入。"
                except Exception:
                    st.session_state.geocode_notice = "已取得座標，但自動查詢地標暫時失敗，請手動輸入。"
                st.rerun()

    if st.session_state.picked:
        st.caption(f"已選位置：{st.session_state.pick_lat:.5f}, {st.session_state.pick_lng:.5f}")
        if st.session_state.geocode_notice:
            st.info(st.session_state.geocode_notice)
    else:
        st.warning("尚未選擇地點。請先在地圖上點選位置，再建立活動。")

    with st.form("create_event"):
        title = st.text_input("活動名稱")
        category = st.selectbox("類別", CATEGORIES)
        event_date = st.date_input("日期", value=date.today())
        event_time = st.time_input("時間", value=time(18, 0))
        place = st.text_input("地標/場館名稱", key="place")
        address = st.text_input("地址或補充說明", key="address")
        host = st.text_input("主揪暱稱")
        capacity = st.number_input("名額（含主揪）", min_value=2, max_value=30, value=6)
        submit = st.form_submit_button("建立活動", type="primary")
    if submit:
        if not st.session_state.picked:
            st.warning("請先在地圖上點選位置，再建立活動。")
        elif not all([title.strip(), place.strip(), address.strip(), host.strip()]):
            st.warning("請填活動、場館、地址和暱稱")
        else:
            payload = {
                "action": "createEvent",
                "title": title.strip(),
                "category": category,
                "date": event_date.isoformat(),
                "time": event_time.strftime("%H:%M"),
                "place": place.strip(),
                "address": address.strip(),
                "capacity": int(capacity),
                "host": host.strip(),
                "lat": st.session_state.pick_lat,
                "lng": st.session_state.pick_lng,
            }
            try:
                if URL:
                    gas_post(payload)
                    fetch_events.clear()
                    fetch_joins.clear()
                else:
                    event_id = f"D{len(st.session_state.demo_events) + 1:03}"
                    st.session_state.demo_events.append({**payload, "id": event_id, "joined": 1})
                    st.session_state.demo_joins.append({"eventId": event_id, "name": host.strip()})
                st.session_state.picked = False
                st.session_state.handled_click = None
                st.session_state.map_key_id += 1
                st.session_state.clear_location_inputs = True
                st.session_state.success_message = "活動已建立。若要再開一團，請重新在地圖上點選位置。"
                st.rerun()
            except Exception as exc:
                st.error(f"建立失敗：{exc}")

st.divider()
st.caption("距離是球面直線距離，不是開車/步行路程。地圖點位座標屬於活動資料；目前位置不存入試算表。地圖與反向地理編碼來源：© OpenStreetMap contributors / Nominatim。")