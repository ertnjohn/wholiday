# C1–C3, C8 — Wholiday web arayüzü (Streamlit).
#
# Çalıştırma (proje kök klasöründen):
#     streamlit run app/app.py
#
# Bu dosya yalnızca ekranı çizer; planı kuran, oteli seçen ve fiyatları çeken kod
# planner/, data/ ve llm/ klasörlerindedir. Streamlit'e bağlı tek klasör burasıdır.
from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

# Streamlit betiği app/ klasöründen çalıştırır; proje kökünü import yoluna ekle
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

import config  # noqa: E402
from app.formatting import (DNA_LABELS, MEAL_LABELS, long_date,  # noqa: E402
                            minutes_ago_text, price_check_text, short_date, transport_text,
                            try_amount)
from app.map_view import build_day_map, zoom_for_span  # noqa: E402
from data.database import create, list_cities  # noqa: E402
from data.price_check import check_latest_price  # noqa: E402
from data.setup_city import setup_city  # noqa: E402
from llm.review_summary import summarize_reviews  # noqa: E402
from planner.build_plan import load_city_data  # noqa: E402
from planner.create_plan import create_plan, remove_stop  # noqa: E402

DEFAULT_CITY = "istanbul"


# ---------------------------------------------------------------------------
# Veri bağlantısı (oturumlar arasında paylaşılır)
# ---------------------------------------------------------------------------

@st.cache_resource
def get_connection():
    # İlk açılışta veritabanı boşsa demo şehri kurulur (ör. Streamlit Cloud'da ilk çalıştırma)
    conn = create()
    if not list_cities(conn):
        setup_city(DEFAULT_CITY, quiet=True)
    return conn


@st.cache_resource
def get_city_data(city: str):
    return load_city_data(city, get_connection())


# ---------------------------------------------------------------------------
# Durum değiştiren işlemler (butonların on_click geri çağrıları)
# ---------------------------------------------------------------------------

def run_plan(inputs: dict, excluded: list[str] | None = None) -> None:
    conn = get_connection()
    excluded = excluded or []
    try:
        plan = create_plan(conn, inputs, excluded, city_data=get_city_data(inputs["city"]))
    except ValueError as ex:
        st.session_state["form_error"] = str(ex)
        return
    st.session_state["form_error"] = None
    st.session_state["inputs"] = inputs
    st.session_state["excluded"] = excluded
    st.session_state["plan"] = plan
    st.session_state["price_check"] = None


def on_remove_stop(node_id: str) -> None:
    # "Bu yeri çıkar" (A6): yerine aynı saate ve bütçeye uyan en iyi alternatif konur, planın
    # geri kalanı (otel, diğer duraklar, diğer günler) değişmez. Uyan yer yoksa plan baştan kurulur.
    old = st.session_state["plan"]
    plan = remove_stop(get_connection(), old, node_id,
                       city_data=get_city_data(old["inputs"]["city"]))
    st.session_state["excluded"] = plan.get("excluded", [])
    st.session_state["plan"] = plan
    st.session_state["price_check"] = None


def on_reset_excluded() -> None:
    run_plan(st.session_state["inputs"], [])


def on_check_price() -> None:
    plan = st.session_state["plan"]
    st.session_state["price_check"] = check_latest_price(get_connection(), plan)


# ---------------------------------------------------------------------------
# Ekranlar
# ---------------------------------------------------------------------------

def init_state() -> None:
    tomorrow = date.today() + timedelta(days=1)
    defaults = {
        **{f"dna_{k}": 3 for k in DNA_LABELS},
        "budget": 15000, "people": 1, "hotel_priority": config.DEFAULT_HOTEL_PRIORITY,
        "arrival_date": tomorrow, "arrival_time": time(10, 0),
        "departure_date": tomorrow + timedelta(days=2), "departure_time": time(18, 0),
        "plan": None, "inputs": None, "excluded": [], "form_error": None,
        "price_check": None, "reviews": {},
    }
    for k, v in defaults.items():
        st.session_state.setdefault(k, v)


def search_screen(cities: list[dict]) -> None:
    # C1 — Arama ekranı. Profil kaydırıcıları oturum boyunca hatırlanır (hesap yok).
    with st.form("search"):
        st.subheader("Tatil DNA'n")
        st.caption("Her kategori için ne kadar ilgilendiğini seç (1 = hiç, 5 = çok).")
        cols = st.columns(5)
        for col, (key, (label, help_text)) in zip(cols, DNA_LABELS.items()):
            with col:
                st.slider(label, 1, 5, key=f"dna_{key}", help=help_text)

        st.subheader("Tatil bilgileri")
        c1, c2, c3 = st.columns(3)
        with c1:
            st.number_input("Bütçe (TL)", min_value=0, step=500, key="budget",
                            help="Otel, giriş ücretleri ve şehir içi taksi dahil toplam bütçe")
            st.selectbox("Destinasyon", options=[c["city"] for c in cities], key="city",
                         format_func=lambda c: next(x["display_name"] for x in cities if x["city"] == c))
        with c2:
            st.date_input("Varış tarihi", key="arrival_date", min_value=date.today(),
                          format="DD.MM.YYYY")
            st.time_input("Varış saati", key="arrival_time", step=timedelta(minutes=30))
        with c3:
            st.date_input("Ayrılış tarihi", key="departure_date", min_value=date.today(),
                          format="DD.MM.YYYY")
            st.time_input("Ayrılış saati", key="departure_time", step=timedelta(minutes=30))
        c4, c5 = st.columns([1, 2])
        with c4:
            st.number_input("Kişi sayısı", min_value=1, max_value=10, step=1, key="people")
        with c5:
            st.radio("Bütçeni neye öncelik vererek harcayalım?",
                     options=list(config.HOTEL_PRIORITIES), key="hotel_priority",
                     format_func=lambda k: config.HOTEL_PRIORITY_NAMES[k], horizontal=True,
                     help="Gezmeye öncelik: para geziye ve yemeğe gider, otel sade olur. "
                          "Dengeli: bütçe arttıkça otel de iyileşir. "
                          "Konfora öncelik: daha iyi otel, gezi daha sade.")
        submitted = st.form_submit_button("Planımı oluştur", type="primary")

    if submitted:
        s = st.session_state
        inputs = {
            "profile": {k: s[f"dna_{k}"] for k in DNA_LABELS},
            "budget_try": s["budget"], "city": s["city"],
            "arrival": datetime.combine(s["arrival_date"], s["arrival_time"]).isoformat(timespec="minutes"),
            "departure": datetime.combine(s["departure_date"], s["departure_time"]).isoformat(timespec="minutes"),
            "people": int(s["people"]), "hotel_priority": s["hotel_priority"],
        }
        with st.spinner("Planın hazırlanıyor…"):
            run_plan(inputs, [])
    if st.session_state.get("form_error"):
        st.error(st.session_state["form_error"])


def stop_card(stop: dict, number: int, from_hotel: bool) -> None:
    tr = transport_text(stop.get("transport"))
    if tr:
        st.caption(("🏨 Otelden çıkış · " if from_hotel else "↓ ") + tr)
    meal = stop.get("kind") == "meal"
    with st.container(border=True):
        left, right = st.columns([5, 1])
        with left:
            title = f"🍽️ {MEAL_LABELS.get(stop.get('meal'), 'Yemek')} · " if meal else ""
            st.markdown(f"**{number}. {stop['start_time']}–{stop['end_time']} · {title}{stop['name']}**")
            if meal:
                price = f"~{try_amount(stop['fee_try'])} (kişi başı ortalamadan tahmini)"
            else:
                price = "Ücretsiz" if stop["fee_try"] == 0 else try_amount(stop["fee_try"])
            details = [stop.get("category", "").capitalize(), price]
            st.caption(" · ".join(d for d in details if d))
            if stop.get("hint"):
                st.caption(f"💡 {stop['hint']}")
        with right:
            st.button("Bu yeri çıkar", key=f"remove_{stop['node_id']}",
                      on_click=on_remove_stop, args=(stop["node_id"],))


def day_map(plan: dict, day: dict) -> None:
    # Günün haritası: noktaya basınca (ya da üzerine gelince) yerin adı ve saati görünür
    import pydeck as pdk
    nodes = {n["node_id"]: n for n in get_city_data(plan["inputs"]["city"]).nodes}
    data = build_day_map(day, nodes, plan.get("hotel"))
    if data is None:
        return
    layers = [
        pdk.Layer("PathLayer", data=[{"path": data["path"]}], get_path="path",
                  get_color=[90, 90, 90, 150], width_min_pixels=3),
        pdk.Layer("ScatterplotLayer", data=data["points"], get_position=["lon", "lat"],
                  get_fill_color="color", get_line_color=[255, 255, 255], stroked=True,
                  line_width_min_pixels=2, get_radius=60, radius_min_pixels=9,
                  radius_max_pixels=18, pickable=True),
        pdk.Layer("TextLayer", data=[p for p in data["points"] if p["label"] != "🏨"],
                  get_position=["lon", "lat"], get_text="label", get_size=13,
                  get_color=[255, 255, 255], get_alignment_baseline="'center'"),
    ]
    lat, lon = data["center"]
    deck = pdk.Deck(
        layers=layers, map_provider="carto", map_style="light",
        initial_view_state=pdk.ViewState(latitude=lat, longitude=lon,
                                         zoom=zoom_for_span(data["span"])),
        tooltip={"html": "<b>{name}</b><br/>{info}",
                 "style": {"backgroundColor": "white", "color": "#222", "fontSize": "13px"}},
    )
    st.pydeck_chart(deck)
    st.caption("Noktaya basınca yerin adı ve saati görünür · Mavi: gezi · Turuncu: yemek · "
               "Kırmızı: otel · Gri çizgi: günün rotası")


def day_tabs(plan: dict) -> None:
    days = plan["days"]
    tabs = st.tabs([short_date(d["date"]) for d in days])
    for tab, day in zip(tabs, days):
        with tab:
            st.markdown(f"##### {long_date(day['date'])}")
            if not day["stops"]:
                st.info("Bu gün için saatlere ve bütçeye uyan bir yer bulunamadı.")
                continue
            for i, stop in enumerate(day["stops"], start=1):
                stop_card(stop, i, from_hotel=(i == 1 and bool(plan.get("hotel"))))
            ret = day.get("return_transport")
            if ret:
                st.caption(f"🏨 Otele dönüş · {transport_text(ret)} · otelde {day['back_time']}")
            day_map(plan, day)


def hotel_panel(plan: dict) -> None:
    hotel = plan.get("hotel")
    st.subheader("Konaklama")
    if not hotel:
        st.info("Aynı gün dönüş olduğu için otel gerekmiyor.")
        return
    with st.container(border=True):
        st.markdown(f"**{hotel['name']}**")
        if hotel.get("rating"):
            reviews = f" ({hotel['review_count']} yorum)" if hotel.get("review_count") else ""
            st.caption(f"⭐ {str(hotel['rating']).replace('.', ',')}{reviews}")
        st.markdown(f"{try_amount(hotel['total_price_try'])} toplam · "
                    f"{try_amount(hotel['nightly_price_try'])} / gece")
        choice = plan.get("hotel_choice") or {}
        if choice.get("group_name"):
            st.caption(f"🏷️ Otel sınıfı: **{choice['group_name']}** "
                       f"({choice['group_count']} fiyat grubundan {choice['group']}.)")
        basis = (f"{choice['priority_name'].lower()} tercihine ve bütçene göre"
                 if choice.get("priority_name") else "bütçene göre")
        cls = (f"{basis} {choice['group_name']} sınıfı oteller arasından"
               if choice.get("group_name") else "uygun oteller arasından")
        if choice.get("reason") == "rating":
            why = (f"{cls} puanı daha yüksek olan seçildi; rotaya en yakın seçenekten "
                   f"ortalama {str(choice['extra_km']).replace('.', ',')} km uzakta")
        else:
            why = f"{cls} plandaki yerlere en yakın olan seçildi"
        why = why[0].upper() + why[1:]
        st.caption(f"Fiyat {minutes_ago_text(hotel['fetched_at'])} · {why}")
        st.button("Son fiyatı kontrol et", on_click=on_check_price)
        result = st.session_state.get("price_check")
        if result:
            level, text = price_check_text(result)
            getattr(st, level)(text)


def cost_panel(plan: dict) -> None:
    c = plan["cost"]
    st.subheader("Maliyet dökümü")
    rows = [("Otel", c["hotel_try"]), ("Giriş ücretleri", c["sightseeing_try"]),
            ("Yemek (tahmini)", c.get("meal_try", 0.0)),
            ("Toplu taşıma", c.get("transit_try", 0.0)), ("Taksi", c["taxi_try"]),
            ("Toplam", c["total_try"]), ("Bütçe", c["budget_try"]),
            ("Serbest paran", c["free_money_try"])]
    st.table({"Kalem": [r[0] for r in rows], "Tutar": [try_amount(r[1]) for r in rows]})
    st.caption(f"Bütçenin %{config.SAFETY_MARGIN * 100:.0f}'i atıştırmalık, alışveriş ve fiyat "
               f"değişimleri için ayrıldı; plan (öğle ve akşam yemekleri dahil) en fazla "
               f"{try_amount(c['plan_limit_try'])} ile kuruldu. Serbest paran bu pay ile "
               "plandan artan tutarı kapsar.")


def review_box(plan: dict) -> None:
    # Otel yorum özeti: plan ekrana geldikten sonra yüklenir (aşamalı yükleme)
    hotel = plan.get("hotel")
    if not hotel:
        return
    st.subheader("Misafirler ne diyor?")
    reviews = st.session_state["reviews"]
    if hotel["hotel_id"] not in reviews:
        with st.spinner("Otel yorumları özetleniyor…"):
            reviews[hotel["hotel_id"]] = summarize_reviews(get_connection(), hotel["hotel_id"],
                                                           hotel["name"])
    summary = reviews[hotel["hotel_id"]]
    if summary is None:
        st.caption("Yorumlara şu an ulaşılamıyor.")
        return
    st.write(summary["summary"])
    meta = ["Kaynak: Google"]
    if summary.get("latest_review_date"):
        meta.append(f"son yorum: {long_date(summary['latest_review_date'])}")
    if summary.get("used_llm"):
        meta.append("yapay zekâ özeti")
    else:
        meta.append("yapay zekâ özeti kullanılamadı")
    st.caption(" · ".join(meta))
    reason = summary.get("llm_error")
    if reason:
        # Nedenini göster ki anahtar ya da kredi sorunu hemen anlaşılsın
        hint = ""
        if "tanımlı değil" in reason:
            hint = " .streamlit\\secrets.toml dosyasında ANTHROPIC_API_KEY satırını kontrol edin."
        elif "HTTP 401" in reason:
            hint = " Anahtar geçersiz; console.anthropic.com'da 'API Keys' bölümünden yeni anahtar oluşturun."
        elif "credit" in reason.lower():
            hint = " Hesapta kredi yok; console.anthropic.com'da 'Billing' sayfasından kredi yükleyin."
        st.caption(f"⚠️ Dil modeli hatası: {reason}.{hint}")


def plan_screen(plan: dict) -> None:
    # C2 — Plan ekranı
    if plan["status"] != "ok":
        st.error(plan["message"])
        if plan["status"] == "insufficient_budget":
            st.caption("Bütçeyi artırmayı, daha kısa kalmayı ya da başka tarihleri denemeyi düşünebilirsin.")
        return

    for w in plan["warnings"]:
        st.warning(w)
    c = plan["cost"]
    m1, m2, m3 = st.columns(3)
    m1.metric("Planın toplamı", try_amount(c["total_try"]))
    m2.metric("Serbest paran", try_amount(c["free_money_try"]))
    m3.metric("Bütçen", try_amount(c["budget_try"]))

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.subheader("Gün gün planın")
        change = plan.get("change")
        if change and not change.get("rebuilt"):
            when = f" ({short_date(change['date'])})" if change.get("date") else ""
            if change.get("day_rebuilt"):
                st.info(f"{change['removed']} çıkarıldı. Yerine aynı saate uyan tek bir yer "
                        f"bulunamadığı için yalnızca o günün planı yeniden düzenlendi{when}; "
                        "otel ve diğer günler değişmedi.")
            elif change.get("added"):
                st.info(f"{change['removed']} çıkarıldı, yerine {change['added']} "
                        f"konuldu{when}. Planın geri kalanı değişmedi.")
            else:
                st.info(f"{change['removed']} çıkarıldı{when}. O saate uyan başka bir yer "
                        "bulunamadığı için serbest zaman bırakıldı; planın geri kalanı değişmedi.")
        if plan.get("excluded"):
            st.caption(f"Çıkardığın yer sayısı: {len(plan['excluded'])}")
            st.button("Çıkardığım yerleri geri al", on_click=on_reset_excluded)
        day_tabs(plan)
        for note in plan.get("notes", []):
            st.caption(f"ℹ️ {note}")
    with right:
        hotel_panel(plan)
        cost_panel(plan)
        review_box(plan)
        url = config.survey_url()
        if url:
            st.divider()
            st.link_button("Planı değerlendir (1–5)", url)


def main() -> None:
    st.set_page_config(page_title="Wholiday", page_icon="🧳", layout="wide")
    init_state()
    st.title("🧳 Wholiday")
    st.caption("Bütçe dostu akıllı tatil planlayıcı · Plan bütçeni asla aşmaz, otel gezi "
               "rotana göre seçilir.")
    if config.hotel_source() == "demo":
        st.info("Demo modu: otel adları ve fiyatları örnek veridir, gerçek değildir. "
                "Gerçek otel verisi için SERPAPI_API_KEY tanımlanmalı.")
    cities = list_cities(get_connection())
    if not cities:
        st.error("Veritabanında şehir yok. Önce: python -m data.setup_city istanbul")
        return
    search_screen(cities)
    plan = st.session_state.get("plan")
    if plan:
        st.divider()
        plan_screen(plan)


if __name__ == "__main__":
    main()
