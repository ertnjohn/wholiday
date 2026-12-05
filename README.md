# Wholiday — Bütçe dostu akıllı tatil planlayıcı (prototip)

Grup 15 · IND 496 / INF 493 · Galatasaray Üniversitesi · Demo şehri: **İstanbul**

Kullanıcı bütçesini, tarihlerini ve 5 kaydırıcılık "Tatil DNA'sını" girer; uygulama
**bütçeyi asla aşmayan** gün gün bir gezi planı kurar (öğle ve akşam yemeği durakları,
otelden çıkış ve otele dönüş dahil), şehir içinde yürüme, toplu taşıma ya da taksiyi seçer,
oteli **gezi rotasına göre** seçer. Planı dil modeli değil, kuralları garanti eden
planlayıcı kurar; dil modeli yalnızca yorum özetlerinde kullanılır.

## Hızlı başlangıç

```bash
pip install -r requirements.txt
python -m data.setup_city istanbul        # veritabanını kurar (wholiday.db)
streamlit run app/app.py                  # tarayıcıda açılır
```

Anahtar olmadan da çalışır: otel verisi **demo** (uydurma, adlarında "(demo)" yazar), yorum
özeti dil modeli olmadan gösterilir. Gerçek veri için `.streamlit/secrets.toml.example`
dosyasını `secrets.toml` olarak kopyalayıp anahtarları girin (ya da ortam değişkeni olarak verin):

| Anahtar | Ne için | Yoksa |
|---|---|---|
| `SERPAPI_API_KEY` | Gerçek otel listesi, fiyatı ve yorumları (Google Hotels) | Demo oteller |
| `ANTHROPIC_API_KEY` | Otel yorum özeti, düğüm puanı scripti | Basit özet (ortalama puan + en yeni yorum) |
| `WHOLIDAY_SURVEY_URL` | Kullanıcı testi anketi bağlantısı | Buton gösterilmez |

**İlk gün yapılacak doğrulama (B1):** anahtarı tanımladıktan sonra
`python -m data.hotels --check` komutu ilk ilçe sorgusuyla tek bir arama yapar ve otellerin koordinat ve TL fiyatıyla gelip gelmediğini gösterir (koordinatı ya da fiyatı olmayan oteller zaten elenir). `--all` tüm ilçeleri (6 arama), `--property` tek otel fiyatı aramasını da (1 arama daha) dener.

## Komutlar

```bash
python -m pytest tests -q                              # 117 birim testi (internet gerekmez)
python -m tests.scenarios                              # senaryo testi (B7), demo otellerle
python -m tests.scenarios --live                       # gerçek SerpApi ile (plan başına 6 arama)
python -m planner.build_plan --budget 5000             # otelsiz örnek gezi planı (konsolda)
python -m data.setup_city istanbul --recompute         # süre matrisini OSRM ile yeniden hesapla
python -m llm.node_scoring data/istanbul/nodes.csv --out puan_onerileri.csv   # C4 (~92 arama)
python -m logs.plan_log --csv plan_kayitlari.csv       # plan kayıtlarını dök (A7)
```

## Yayına alma (Streamlit Community Cloud, C8)

1. Depoyu GitHub'a gönderin (`wholiday.db` ve `secrets.toml` gönderilmez).
2. share.streamlit.io → New app → ana dosya: `app/app.py`.
3. Settings → Secrets bölümüne anahtarları yapıştırın.
4. Uygulama ilk açılışta veritabanını CSV'lerden kendisi kurar.

> Dikkat: bulutta SQLite dosyası kalıcı değildir; uygulama uyuyup yeniden başlarsa plan ve
> fiyat kontrol kayıtları silinir. Kullanıcı testinden hemen sonra kayıtları dışa aktarın ya da
> testi yerel bilgisayarda yapın.

## Klasörler ve parçalar

```
wholiday/
├── config.py               ortak ayarlar (%15 güvenlik payı, 60 dk önbellek...)
├── data/
│   ├── database.py         A1  SQLite şeması
│   ├── node_loader.py      A2  düğüm CSV'sini doğrulama ve yükleme
│   ├── travel_matrix.py    A3  süre matrisleri (OSRM + Boğaz farkındalıklı tahmin)
│   ├── setup_city.py       A   bir şehri tek komutla kurma
│   ├── hotels.py           B1  SerpApi (6 ilçe araması, tek otel fiyatı) ve demo sağlayıcı
│   ├── hotel_cache.py      B2  60 dk önbellek, hata durumunda son liste, paralel arama
│   ├── price_check.py      C6  son fiyatı kontrol et
│   └── istanbul/           İstanbul verisi + SOURCES.md (hangi değer doğrulandı)
├── planner/
│   ├── scoring.py          A4  profil–düğüm uygunluk puanı (EM ile kesinleşecek)
│   ├── build_plan.py       A5–A6 sezgisel gezi planı, "bu yeri çıkar"
│   ├── transport.py        B4  yürüme / toplu taşıma / taksi seçimi
│   ├── budget.py           B3  plan sınırı, en az bütçe, serbest para
│   ├── hotel_selection.py  B5  fiyat grubu (otel sınıfı) + rota odaklı otel seçimi
│   ├── create_plan.py      B5  ana akış
│   └── validation.py       C7  plan doğrulayıcı
├── llm/
│   ├── client.py           dil modeli istemcisi
│   ├── review_summary.py   C5  otel yorum özeti
│   └── node_scoring.py     C4  düğüm puanı öneri scripti
├── logs/plan_log.py        A7  plan kayıtları
├── app/                    C1–C3 Streamlit arayüzü (app.py), biçimlendirme, harita verisi
└── tests/                  birim testleri + scenarios.py (B7)
```

## Proje kararlarının koddaki karşılığı

| Karar (bağlam Bölüm 4) | Nerede |
|---|---|
| 3 zorunlu alan; isteğe bağlı kişi sayısı ve bütçe önceliği (varsayılan Dengeli) | `app/app.py` arama formu |
| 5 kaydırıcı, oturum boyunca hatırlanır, hesap yok | `app/app.py` (session_state) |
| Tek toplam sınır, %15 güvenlik payı, serbest para | `planner/budget.py`, `create_plan.py` |
| Önce en ucuz otel güvenceye alınır; "en az X TL gerekiyor" | `create_plan.py` adım 3–4 |
| Önce gezi planı, sonra rotaya en yakın otel | `create_plan.py` adım 5–7, `hotel_selection.py` |
| Otel listesi 6 ilçe aramasıyla (Kadıköy, Üsküdar, Beşiktaş, Şişli, Fatih, Beyoğlu), tekilleştirilir | `data/hotels.py`, `data/istanbul/city_settings.csv` (`hotel_query`) |
| Bütçe dengesi: kullanıcı önceliğini seçer (Gezmeye öncelik / **Dengeli** / Konfora öncelik); otel payı = plan sınırı × %25 / %45 / %65, gezi kurulmadan önce ayrılır (geziye öğün + ulaşım tabanı kalır, en ucuz otelden az olmaz) | `planner/create_plan.py` (`hotel_budget`, `trip_floor`), `config.py` (`HOTEL_PRIORITIES`), `app/app.py` |
| Oteller fiyata göre 5 gruba bölünür; ortancası otel payını geçmeyen en üst grup seçilir, grup içinde rotaya en yakın (0,5 km içinde puanı yüksek) otel | `planner/hotel_selection.py`, `config.py` |
| 60 dk önbellek, "x dk önce güncellendi", hata olursa son liste | `data/hotel_cache.py` |
| Son fiyat kontrolü (tek otel araması), %5 uyarısı, kayıt | `data/price_check.py` |
| Tek plan + "bu yeri çıkar": yerine aynı saate ve bütçeye uyan en iyi alternatif konur, planın geri kalanı (otel, diğer günler, o günün diğer durakları) değişmez; uymazsa yalnızca o gün, o da olmazsa plan baştan kurulur | `build_plan.py` (`replace_stop`), `create_plan.py` (`remove_stop`), `app.py` |
| Yorumlar yalnızca Google, 2 yıl kuralı, kaynak ve tarih gösterilir | `llm/review_summary.py` |
| Düğüm puanları LLM önerisi, veritabanına doğrudan yazılmaz | `llm/node_scoring.py` |
| Yürüme, toplu taşıma ve taksi (toplu taşıma taksiden 20 dk'dan fazla yavaşsa taksi) | `planner/transport.py` |
| Günün ilk durağına otelden ve gün sonunda otele ulaşım plana ve bütçeye dahil | `create_plan.py` (2. geçiş), `build_plan.py` (`base`) |
| Her güne öğle (12:00–14:30) ve akşam (19:00–21:30) yemeği durağı | `build_plan.py`, `data/istanbul/nodes.csv` (`meal` sütunu) |
| Günlük harita: numaralı duraklar, rota çizgisi, noktaya basınca ad ve saat | `app/map_view.py`, `app.py` `day_map` |
| Aşamalı yükleme (plan önce, yorum özeti sonra) | `app.py` `review_box` |
| Senaryo testi (T2, T7, "en az X TL"), yük testi yok | `tests/scenarios.py` |

## Ortak veri formatları (Türkçe adların İngilizce karşılıkları)

| Bağlam dosyasında | Kodda |
|---|---|
| `plan_kur` / `ulasim_sec` / `plan_olustur` | `build_plan` / `choose_transport` / `create_plan` |
| `otelleri_getir` / `plan_dogrula` | `get_hotels` / `validate_plan` |
| `son_fiyat_kontrol` / `yorum_ozeti` | `check_latest_price` / `summarize_reviews` |
| düğüm, şehir, tür, tip | `node`, `city`, `category`, `node_type` |
| doğa, tarih, macera, dinlenme, kalabalık | `nature`, `history`, `adventure`, `relaxation`, `crowd` |
| gunler / duraklar / ulasim (yurume, taksi) | `days` / `stops` / `transport` (`walk`, `taxi`) |
| maliyet: otel, gezi, taksi, toplam, plan sınırı, serbest para | `cost`: `hotel_try`, `sightseeing_try`, `taxi_try`, `total_try`, `plan_limit_try`, `free_money_try` |

## Bilinen sınırlar

- **SerpApi kotası:** plan başına otel listesi 6 + yorum 1 = **7 arama**
  (ücretsiz plan ayda 250, saatte 50). Aynı arama 60 dk içinde önbellekten gelir; geliştirirken
  demo otelleri kullanın.
- **Bütçe önceliği bağlam dosyasındaki "dağılıma planlayıcı karar verir" kararını değiştirir**
  (otel payı gezi kurulmadan ayrılır). Oranlar (%25/%45/%65) EM'in gerekçelendireceği ayarlardır.
- **T7 ölçümü** seçilen oteli kalan paraya sığan EN UCUZ otelle karşılaştırır; otel artık bütçeye göre
  bir sınıftan seçildiği için en ucuz otel merkezdeyse T7 negatif çıkabilir.
- **Süre matrisi şu an tahmini.** Kod internetsiz bir ortamda yazıldı; OSRM'ye ulaşılamadı.
  İnternetli bir bilgisayarda `python -m data.setup_city istanbul --recompute` çalıştırılıp
  oluşan `data/istanbul/travel_matrix.csv` depoya eklenmeli.
- **Arayüz gerçek Streamlit'te denenmedi** (ortamda kurulu değildi); bir Streamlit taklidiyle
  uçtan uca test edildi. İlk çalıştırmada küçük görünüm düzeltmeleri gerekebilir.
- **Toplu taşıma süreleri tahmindir.** Hat ve sefer verisi (GTFS) kullanılmıyor; süre
  "durağa yürüme + bekleme (12 dk) + mesafe / 18 km/sa", Avrupa–Asya arası +15 dk olarak
  hesaplanır. Ücret İstanbulkart tam bilet ve aktarma tarifesinden gelir. Hangi hattın
  kullanılacağı gösterilmez.
- **Yemek fiyatları kişi başı ortalama tahmindir** ve maliyete "Yemek (tahmini)" olarak girer.
  Güvenlik payı (%15) artık atıştırmalık, alışveriş ve fiyat değişimleri içindir.
- **Otel ulaşımı iki geçişle kurulur:** otel önce otelsiz plana göre seçilir, sonra plan otel
  başlangıç/bitiş noktası olacak şekilde yeniden kurulur. İkinci plan ilkinden biraz farklı
  olabilir. Varış günü otele bırakılan bagaj, ayrılış günü de otelden alınacak bagaj için
  gün otelde başlar ve biter.
- Otel matriste olmadığı için otel yollarının süresi her zaman tahminidir.
- **"Bu yeri çıkar" sırası:** (1) yerine aynı öğüne uygun başka bir yemek mekânı ya da başka bir
  gezi yeri konur; o günün sonraki durakları yerinde kalır, yetişilemiyorsa saatleri biraz ileri
  kayar. (2) Gezi yerinin yerine bir şey sığmazsa o saat serbest zaman olarak boş kalır.
  (3) Olmuyorsa yalnızca o gün yeniden kurulur. (4) O gün öğünsüz kalacaksa plan baştan kurulur
  ve ekranda uyarı çıkar. Şehirde 100 yemek mekânı var; uzun tatillerde bir semtteki mekânlar tükenirse (4) daha sık olur.
  "Çıkardığım yerleri geri al" planı her zaman baştan kurar.
- Aynı gün dönüşte (otel yok) günün ilk durağına ve dönüşe ulaşım plana dahil değildir.
- **Planlayıcı sezgiseldir** (greedy + 10 ağırlık denemesi + günde en fazla 6 durak); en iyi
  sonucu garanti etmez. Puan formülü (`scoring.py`) EM ile kesinleşecek.
- Veri taslağının hangi kısmının doğrulandığı `data/istanbul/SOURCES.md` dosyasında.

Kod kuralı: değişken, fonksiyon, dosya ve veritabanı adları İngilizce; yorumlar Türkçe ve
`#` ile; ekranda görünen her şey Türkçe.
