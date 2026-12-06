# İstanbul verisi — kaynaklar ve doğrulama durumu

Bu klasördeki veri bir **taslaktır**. Proje kararına göre düğüm verisi EM'ciler tarafından
resmî kaynaklardan kontrol edilip düğüm tablosuna (Google Sheets) aktarılmalıdır. Aşağıda
hangi değerin doğrulandığı, hangisinin tahmin olduğu yazıyor. Araştırma tarihi: 30 Kasım 2026.

## Doğrulananlar

| Değer | Kaynak |
|---|---|
| Taksi açılış 71,94 TL, km 47,92 TL (20.07.2026'dan itibaren) | İBB 2026 ücret tarifesi (tuhim.ibb.gov.tr) |
| Topkapı Sarayı yerli kombine bilet 500 TL; salı kapalı | TGRT Haber, Haziran 2026 |
| Kısa Boğaz Turu yerli 170 TL | e-yasamrehberi.com, Şehir Hatları 2026 tarifesi |
| Dolmabahçe Sarayı pazartesi kapalı, 09:00–17:00 | istanbul.com |
| Galata Kulesi her gün 08:30–23:00 | istanbul.com |
| Miniatürk her gün 09:00–19:00, Müzekart geçmez | miniaturk.com.tr |
| Panorama 1453 salı–pazar 08:30–16:30, pazartesi kapalı | thebettervacation.com |
| Müzekart yıllık 300 TL, Bakanlık müzelerinde geçerli | Euronews, Kasım 2026 |
| İstanbulkart elektronik tam bilet 46,20 TL (20.07.2026'dan itibaren) | Habertürk, GZT (İBB Meclisi kararı) |
| İstanbulkart 1. aktarma 34,40 TL | karekod.org 2026 tarifesi |

## Tahmin olanlar (EM kontrol etmeli)

- **Koordinatlar:** yaklaşıktır (±100–200 m). Google Maps'ten kontrol edilmeli.
- **Kısa mesafe taksi alt sınırı (231 TL):** Şubat 2026'daki 210 TL + Temmuz zammı (%10) varsayımı.
- **Giriş ücretleri:** Topkapı ve Boğaz turu dışındakiler tahmindir. Bakanlık müzelerinde
  Müzekart sahipleri ücretsiz girer; tablodaki ücret Müzekart'ı olmayan yerli ziyaretçi içindir.
  - Yerebatan Sarnıcı Haziran 2026'da Vakıflar'a devredildi; yerli ziyaretçi ücreti belirsiz, 0 yazıldı.
  - Galata Kulesi (650 TL) 2023 tarifesidir; güncel değildir.
  - Çemberlitaş Hamamı (2.500 TL), Kız Kulesi (750 TL), Çamlıca Kulesi (450 TL), Miniatürk (990 TL),
    müzeler (200–650 TL) tahmindir.
- **Açılış saatleri:** doğrulananlar dışındakiler tipik saatlerdir. Camilerde cuma öğlen namazı
  nedeniyle cuma 14:30'dan sonra ziyaret varsayıldı. Kış/yaz saati farkları yansıtılmadı.
- **4 Aralık'ta eklenenler (gezi ist65–ist88, yemek ist89–ist100):** hepsinin saatleri, ücretleri,
  koordinatları ve DNA puanları tahmindir. Yemek tarafında Develi, Hünkar, Hayvore ve Lokanta Maya
  tek işletmedir; diğerleri bölgedir (ör. Kumkapı Meyhaneleri, Moda Caddesi Restoranları).
- **Yemek mekânları (toplam 100: ist47–ist64, ist89–ist100, ist101–ist170):** kişi başı ortalama
  hesaplar, açılış saatleri, kapalı günler, koordinatlar ve hangi öğüne uygun oldukları tahmindir.
  Bazıları tek bir işletme değil bir bölgedir (ör. Kadıköy Balıkçılar Çarşısı, Kadınlar Pazarı
  büryan salonları, Nevizade meyhaneleri, Galata Köprüsü altı balık restoranları).
  - ist101–ist170 (70 mekân) 4 Aralık 2026'da eklendi. Mekânlar 2026 tarihli rehberlerde
    (Michelin 2026, yemek.com, oggusto, Time Out İstanbul, yummyistanbul, Lonely Planet) ve
    Foursquare listelerinde geçen yerlerden seçildi; her birinin hâlâ açık olduğu tek tek
    kontrol edilmedi. EM'ciler Google Maps'ten açık olup olmadığını, saatleri ve konumu
    doğrulamalı.
  - Meyhaneler ve tadım menüsü sunan restoranlar yalnızca akşam yemeği (`dinner`),
    kahvaltıcılar ve çarşı/esnaf lokantaları yalnızca öğle yemeği (`lunch`) olarak işaretlendi.
  - Tadım menülü restoranların (Nicole, Mikla, Neolokal, Gallada) fiyatı 7.000–8.000 TL
    olarak varsayıldı; gerçek tadım menüsü fiyatları bundan yüksek olabilir.
- **Toplu taşıma süresi:** hat verisi yok; durağa yürüme + bekleme 12 dk, ortalama hız 18 km/sa,
  Avrupa–Asya arası +15 dk ve bir aktarma, 6 km'den uzun yolda bir aktarma varsayıldı.
- **Kısa Boğaz Turu:** günde bir sefer; kalkış 14:30 varsayıldı (tarifeden kontrol edilmeli).
- **DNA puanları (doğa, tarih, macera, dinlenme, kalabalık) ve ipuçları:** ekip taslağıdır.
  `python -m llm.node_scoring` scriptiyle Google yorumlarından öneri alınıp EM onayıyla güncellenmeli.
- **Süre matrisi (`travel_matrix.csv`):** bu sürümde **tahmini** (internet olmadan hesaplandı:
  kuş uçuşu x 1,3; Boğaz geçişleri köprü/tünel üzerinden). İnternet erişimi olan bir
  bilgisayarda `python -m data.setup_city istanbul --recompute` ile OSRM'den gerçek yol
  süreleri alınmalı ve dosya depoya yeniden eklenmeli.

## Trafik katsayısı (traffic.csv)

Gün tipi (hafta içi / cuma / cumartesi / pazar) ve saat aralığına göre trafik katsayısı:
o saatte yolda geçen süre ÷ trafiksiz süre. Taksi süresi bu katsayıyla çarpılır. Toplu taşımada hat
verisi olmadığı için yolun yarısı trafiğe açık (otobüs) sayılır: yol süresi × (1 + (katsayı − 1) × 0,5);
durağa yürüme/bekleme ve yaka değiştirme süresi etkilenmez.
Değerler **tahminidir**; TomTom Trafik Endeksi İstanbul 2025 verisine göre ayarlanmıştır
(ortalama sıkışıklık %62, yoğun saat ortalama hızı ~21 km/sa):
https://www.tomtom.com/traffic-index/istanbul-traffic/
