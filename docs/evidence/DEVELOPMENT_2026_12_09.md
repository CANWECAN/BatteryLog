# BatteryLog — 9 Aralık 2026 geliştirme raporu

**Durum:** Yerel geliştirme tamamlandı; süreli koşu isteğinle durduruldu; hosted CI beklemede. **Merge yapılmadı.**

Değişiklikler Windows PC'ndeki ayrı geliştirme dalında; derleme ve doğrulamalar burada yürütüldü.
Yerel çalışma başlangıcı 00:08, ayrılan bütçe 150 dakika.
PC kapanınca son doğrulama kaydı 01:59:58'de kaldı; sabah yeniden bağlanıldı.
Sabah ek doğrulama 11:26'da başladı ve senin isteğinle 11:59'da durduruldu.
Planlanan 12:04 bitişine ulaşıldığı veya **kesintisiz 150 dakika çalışıldığı iddia edilmez**;
PC'nin kapalı olduğu süre çalışma süresine eklenmedi. Bu raporun güncelleme zamanı 12:00:26 (Türkiye saati).
Doğrulanan yazılım kaynağı: [0237821](https://github.com/CANWECAN/BatteryLog/commit/0237821fbd94944512167b7b77342bfc0c1e7d57).
Dal: `feature/desktop-interpretation-20261209`. Ana dal ve yayımlanmış sürüm bu çalışma kapsamında değiştirilmedi.

## Ne eklendi?

1. **Masaüstünden yorum raporu:** Tek dosya modunda yorum seçeneği ve isteğe bağlı bağlam JSON'u seçimi.
   Mevcut yorum CLI'ı kullanılır; mühendislik PASS/FAIL/NOT_EVALUATED sonucu korunur.
   Fiziksel yorum ayrı gösterilir. Büyük dosya hash kontrolleri Tk olay döngüsünü bloke etmez.
   İptal, bozuk bağlam, değişen kaynak ve eksik kanıt tamamlanmış rapor gibi sunulmaz.
2. **BMS şikâyetlerinden seçilen ek özellik:** `experimental soc-review`, kaydedilmiş SOC
   yüzdesindeki ani değişimleri tam zaman/büyüklük kanıtıyla listeler. Sütunlar, birimler,
   yüzde-puan eşiği ve izin verilen zaman boşluğu açıkça seçilir.
   Tam olay listesi JSONL'dedir; HTML ilk 50 olayı gösterir.
   SOC doğruluğu, gerçek kapasite ve fiziksel arıza nedeni değerlendirilmez.

Yeni SOC akışı CSV içindir; GUI içinde ayrı bir SOC ayar ekranı veya doğrudan MDF/CAN
çözümü eklenmedi. Yerel örneği tek tıkla açmak için ayrıca bir başlatıcı hazırlandı.
Araştırma gerekçesi ve üretici kaynakları [SOC sözleşmesinde](../SOC_STEP_REVIEW.md) yer alıyor.

## Doğrulama

| Yerel ortam | Başarılı test | Skip | Core kapsamı |
| --- | ---: | ---: | ---: |
| Python 3.13 + MF4/CAN | 3,757 | 3 | %97.28 |
| Python 3.11 + NumPy 1.26 / pandas 2.2 / PyYAML 6 | 3,606 | 5 | %96.91 |

%95 Core eşiği korundu. Gerçek Tk kontrolleri gerekli tutularak çalıştırıldı.
Minimum ortamda optional MF4 paketi kurulmadı; MF4 diğer yerel ortam ve paket kurulumlarında kontrol edildi.
Ruff, biçim kontrolü, 58 kaynak dosyada mypy, pip bağımlılık kontrolü ve git diff kontrolü geçti.

Wheel, sdist ve iki temiz kurulumda **101 runtime/kaynak dosyası**
test edilen kaynakla byte olarak eşleşti. Son testler ve yeni kurulu-paket kontrolü sdist içinde doğrulandı.
Kurulu API/console SOC eşitliği, olay/hash kanıtı ve kurulu masaüstü yorum işçisinin
PASS/FAIL/NOT_EVALUATED yolları geçti. LICENSE, NOTICE ve donmuş sonuç şemaları değişmedi.
Bulutta çalışmama talebin nedeniyle hosted CI başlatılmadı; plandaki bu kontrol beklemede.
Linux/macOS ve barındırılan CI için yeni başarı iddia edilmez. Yerel testler bu bekleyen kontrolün yerine geçmiş sayılmaz.

Büyük CSV işlenirken iptalde Windows başlatıcısının alt süreci ayrıca izlendi:
normal analiz ve yorum modunda CANCELLED, yarım çıktı yok ve yaşayan alt süreç yok sonucu alındı.

## Süreli iptal ve yayımlama koşusu

Koşu iki bölümdür; PC kapalıyken geçen süre sayılmaz. İlk bölümün ham JSONL'inde
bir ek başarılı satır bulunsa da toplamda yalnızca kalıcı durum kaydındaki 10.030
senaryo sayıldı. Sabah koşusunda da son kalıcı checkpoint esas alındı; ek veya yarım
senaryolar toplamın dışında tutuldu. Kullanıcının durdurma talebi zaman bütçesinin önüne geçti.
Tamamlanan kayıtlarda beklenen/gerçekleşen sonuç uyuşmazlığı yok; zaman hedefinin tümü tamamlandı sayılmaz.

| Bölüm başlangıcı | Son doğrulama | Durum | Tamamlanan senaryo |
| --- | --- | --- | ---: |
| 2026-12-09T00:39:27.930840+03:00 | 2026-12-09T01:59:58.809497+03:00 | interrupted_by_pc_shutdown | 10,030 |
| 2026-12-09T11:26:37.191426+03:00 | 2026-12-09T11:59:38.339481+03:00 | stopped_by_user | 4,040 |

Başlangıç: 2026-12-09T00:39:27.930840+03:00. Son kayıt: 2026-12-09T11:59:38.339481+03:00.
Durum: **stopped_by_user**. Tamamlanan senaryo: **14,070**;
gerçek Tk arayüzüyle çalıştırılan: **1,171**.
Bu sayılar dokuz tür yazılım senaryosunun tekrarlı çalıştırmalarıdır;
binlerce farklı test fikri veya bağımsız fiziksel saha kaydı anlamına gelmez.
Koşu 38fcbfc ile başladı; sonraki test-only komitle runtime dosyaları değişmedi.
Dört runtime dosyasının hash'leri test edilen kaynakla eşleştirildi ve koşu boyunca izlendi.
Gözlenen en uzun doğrudan poll çağrısı 104.09 ms.
Bu değer bu koşunun gözlemidir; genel bir gecikme garantisi değildir.
PC kapanırken yarım kalan koşuda `.pending` klasörü kaldığı da görüldü; `results`
olarak yayımlanmamış ve tamamlanan senaryolara eklenmemiştir. Kanıtlar korunmuştur.
Bu, belgelenen güç kesintisi davranışıdır; otomatik kurtarma veya yarım işi sürdürme özelliği eklenmedi.

| Senaryo | Tamamlanan koşu |
| --- | ---: |
| cancel_after_cli | 1,655 |
| cancel_running | 1,533 |
| cancel_verifying | 1,598 |
| changed_context | 1,499 |
| changed_result | 1,592 |
| changed_source | 1,541 |
| complete | 1,599 |
| missing_config | 1,461 |
| verification_error | 1,592 |

Önceki tamamlanmış raporların korunması, okuyucu bitmeden dosya silinmemesi,
kaynak/bağlam/sonuç değişikliklerinin reddi ve iptalde rapor düğmesinin açılmaması denetlendi.
Koşu; fiziksel BMS arızası veya sensör doğruluğu değerlendirmesi değildir.

## Bellek ve olay bütünlüğü

| Sentetik satır | Olay | Tepe süreç ağacı RSS | Analiz API süresi |
| --- | ---: | ---: | ---: |
| 5,000 | 0 | 90.8 MiB | 0.10 s |
| 500,000 | 0 | 91.8 MiB | 5.02 s |
| 2,000,000 | 0 | 91.8 MiB | 20.32 s |
| 100,000 | 99,999 | 91.5 MiB | 2.49 s |

İki milyon satırın girdi boyutu 66.000.016 bayttı. 100 bin yoğun satırda 99.999 olayın
tamamı 30.105.279 baytlık JSONL içinde korundu. Bunlar bu PC'deki sentetik ölçümlerdir.
Bellek ölçümü Windows başlatıcısıyla birlikte alt süreçleri toplar.
Girdi snapshot'ı ve tam olay listesi için disk alanı gerekir.

## Önbellekli gerçek CAN kaydıyla yazılım kontrolü

Toplam 118,053 CAN çerçevesi incelendi.
0x292'den aynı **3.001 kaydedilmiş CAN çerçevesine** ait dört SOC serisi çıkarıldı;
12.004 seri satırı, dört bağımsız fiziksel ölçüm kampanyası olarak sunulmaz.
Manuel bit çözümü ile DBC çözümü, ardından bağımsız olay aritmetiği eşleşti.

| Sinyal | Seri satırı | Seçilen eşikte olay | Uygunluk |
| --- | ---: | ---: | --- |
| UI_SOC | 0 | — | NO_CAPTURED_SAMPLES |
| SOCmin292 | 3,001 | 0 | OBSERVATIONS_ONLY |
| SOCUI292 | 3,001 | 0 | OBSERVATIONS_ONLY |
| SOCmax292 | 3,001 | 0 | OBSERVATIONS_ONLY |
| SOCave292 | 3,001 | 0 | OBSERVATIONS_ONLY |

5 yüzde-puan / 2 saniye örnek sınırlarında bu kayıtta sıçrama bulunmadı.
Etiketli gerçek SOC referansı, reset kaydı ve bağımsız fiziksel kalibrasyon yoktur.
DBC birimi ve candump saatinin saniye kabulü bu yazılım karakterizasyonunda açık beyan olarak kullanıldı.
Ham log ve DBC değiştirilmedi; hash'leri [kanıt özetindedir](DEVELOPMENT_2026_12_09.json).

## Sabah açmak için

- Ana arayüz: `%USERPROFILE%\Berk-Automotive-Lab\builds\BatteryLog-Review-20261209.cmd`
- SOC örneği: `%USERPROFILE%\Berk-Automotive-Lab\builds\BatteryLog-SOC-Demo-20261209.cmd`
- Üç sonuç örneği: `%USERPROFILE%\Berk-Automotive-Lab\builds\BatteryLog-Three-Results-20261209.cmd`

Üç sonuç örneği, aynı 0,2 V hücre farkını 0,5 V sınırıyla PASS, 0,05 V sınırıyla FAIL
ve etkin kural olmadan NOT_EVALUATED olarak gösterir. Üçünde de fiziksel yorum NOT_EVALUATED kalır.
Raporlar kurulu paketle üretilmiş ve hash ilişkileri doğrulanmıştır.

Ana arayüzde Try demo… sonrasında Interpretation review kutusunu açıp Run review seçilebilir.
SOC örneğinde +40 ve -30 yüzde-puan olayı ile beklenen INCOMPLETE boşluk sonucu görünür.
İnceleme klasörünü taşımadan kullan; sanal ortam yolları mevcut konumuna bağlıdır.

## İncelemede bilmen gerekenler

- Bu bir geliştirme dalı ve yerel inceleme paketidir; sürüm/tag/PyPI yayını yapılmadı.
- SOC gözlemleri otomatik olarak “BMS bozuk”, “hücre zayıf” veya “SOC doğru” sonucuna dönüşmez.
- İptal/yayımlama testleri ve sentetik ölçümler fiziksel teşhis başarımı değildir.
- İlk turlarda Windows konsol satır sonu ve Decimal bayrak eşitliği testleri düzeltildi.
  Minimum test ortamının eski setuptools sürümü proje gereği güncellendi.
- Ana analiz hesapları, donmuş şemalar ve lisans dosyaları korunmuştur.
  Yeni işlevler daha fazla bağımsız saha kaydıyla değerlendirilebilir.
