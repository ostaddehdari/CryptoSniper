# S31-W06 — اصلاح داده بازار و نمودار

ترتیب اجرا S31-W06-T01 تا T28، به تأیید مالک در ۱۹ دسامبر ۲۰۲۶. برای جلوگیری از نصب پیش از تست، T24 آماده‌سازی release و T28 استقرار بعد از T25–T27 است. همه تست‌ها بدون سفارش واقعی و بدون تغییر Live gates انجام می‌شوند.

| شناسه | Issue | تسک | معیار پذیرش |
|---|---|---|---|
| S31-W06-T01 | [#22](https://github.com/ostaddehdari/CryptoSniper/issues/22) | اصلاح API تاریخچه Nobitex | دریافت OHLCV و نگاشت زمان، نماد و واحد واقعی نوبیتکس؛ fixture معتبر و خطاهای پاسخ. |
| S31-W06-T02 | [#23](https://github.com/ostaddehdari/CryptoSniper/issues/23) | اصلاح API تاریخچه Bitunix | دریافت کندل تاریخی Bitunix با نماد Spot و interval صحیح؛ بررسی قرارداد پاسخ و خطا. |
| S31-W06-T03 | [#24](https://github.com/ostaddehdari/CryptoSniper/issues/24) | اصلاح API تاریخچه Binance | دریافت OHLCV Spot برای نماد و interval صحیح؛ نگاشت و اعتبارسنجی پاسخ. |
| S31-W06-T04 | [#25](https://github.com/ostaddehdari/CryptoSniper/issues/25) | اصلاح API تاریخچه LBank | دریافت OHLCV با پارامترهای بازار و interval صحیح؛ نگاشت و خطا. |
| S31-W06-T05 | [#26](https://github.com/ostaddehdari/CryptoSniper/issues/26) | اصلاح API تاریخچه WEEX | دریافت OHLCV Spot با قرارداد معتبر و آزمون fixture. |
| S31-W06-T06 | [#27](https://github.com/ostaddehdari/CryptoSniper/issues/27) | اصلاح API تاریخچه Ourbit | دریافت OHLCV با قرارداد معتبر و آزمون fixture؛ unsupported صریح در صورت نبود API. |
| S31-W06-T07 | [#28](https://github.com/ostaddehdari/CryptoSniper/issues/28) | یکسان‌سازی واحد ریال، تومان و تتر | واحد قیمت از قرارداد بازار استخراج شود؛ تبدیل دقیق و عدم تبدیل دوباره؛ برچسب روشن. |
| S31-W06-T08 | [#29](https://github.com/ostaddehdari/CryptoSniper/issues/29) | بارگذاری حداقل ۳۰۰ کندل | هنگام انتخاب بازار، در صورت وجود حداقل ۳۰۰ کندل مرتب و بدون تکرار بارگذاری شود. |
| S31-W06-T09 | [#30](https://github.com/ostaddehdari/CryptoSniper/issues/30) | پشتیبانی تایم‌فریم‌ها | تایم‌فریم معتبر، نگاشت provider، زمان‌بندی و پاکسازی داده با تغییر interval. |
| S31-W06-T10 | [#31](https://github.com/ostaddehdari/CryptoSniper/issues/31) | به‌روزرسانی زنده کندل جاری | تغییر قیمت، OHLC آخرین بازه را اصلاح کند؛ تاریخچه ثابت و volume معتبر بماند. |
| S31-W06-T11 | [#32](https://github.com/ostaddehdari/CryptoSniper/issues/32) | تشکیل کندل جدید | در مرز بازه کندل جدید ساخته و داده دیررس و زمان‌بندی آزموده شود. |
| S31-W06-T12 | [#33](https://github.com/ostaddehdari/CryptoSniper/issues/33) | اصلاح مقیاس محور قیمت | محدوده بر اساس کندل واقعی و سطوح معتبر، بدون فشرده‌سازی غیرضروری. |
| S31-W06-T13 | [#34](https://github.com/ostaddehdari/CryptoSniper/issues/34) | جلوگیری از محور منفی در Spot | محدوده غیرمنفی، precision مناسب و حفظ قابلیت نمایش قیمت کوچک. |
| S31-W06-T14 | [#35](https://github.com/ostaddehdari/CryptoSniper/issues/35) | خطوط Entry و TP1–TP4 و SL | سطوح معتبر و به‌روزرسانی همزمان فرم؛ خطوط فقط نمایشی و بدون اثر سفارش. |
| S31-W06-T15 | [#36](https://github.com/ostaddehdari/CryptoSniper/issues/36) | ذخیره تاریخچه در PostgreSQL | کلید یکتای provider/market/interval/open_time، upsert و مهاجرت بدون حذف داده. |
| S31-W06-T16 | [#37](https://github.com/ostaddehdari/CryptoSniper/issues/37) | بازیابی تاریخچه هنگام قطعی API | داده ذخیره‌شده با وضعیت stale و سن داده، بدون عدد ساختگی. |
| S31-W06-T17 | [#38](https://github.com/ostaddehdari/CryptoSniper/issues/38) | تلاش مجدد و محدودیت API | backoff محدود، رعایت rate-limit و کنترل درخواست‌های هم‌زمان. |
| S31-W06-T18 | [#39](https://github.com/ostaddehdari/CryptoSniper/issues/39) | ثبت جزئیات خطای API | provider، market، timeframe و علت طبقه‌بندی‌شده در مرکز عملیات، بدون اسرار. |
| S31-W06-T19 | [#40](https://github.com/ostaddehdari/CryptoSniper/issues/40) | زوم و جابه‌جایی نمودار | کنترل زوم و پن قابل استفاده روی موبایل و دسکتاپ، بدون از دست رفتن تاریخچه. |
| S31-W06-T20 | [#41](https://github.com/ostaddehdari/CryptoSniper/issues/41) | Crosshair و OHLCV | نمایش زمان و OHLCV کندل مورد اشاره با فرمت دقیق. |
| S31-W06-T21 | [#42](https://github.com/ostaddehdari/CryptoSniper/issues/42) | بارگذاری تاریخچه قدیمی‌تر | در حرکت به عقب صفحه‌بندی تاریخچه بدون تکرار و حفظ موقعیت دید. |
| S31-W06-T22 | [#43](https://github.com/ostaddehdari/CryptoSniper/issues/43) | جلوگیری از ترکیب داده صرافی‌ها | کلیدهای تفکیک داده، جلوگیری از race تغییر سریع بازار/صرافی/تایم‌فریم. |
| S31-W06-T23 | [#44](https://github.com/ostaddehdari/CryptoSniper/issues/44) | هماهنگی قیمت با فرم معامله | قیمت، واحد و زمان با بازار منتخب و preview هماهنگ باشد؛ بدون ارسال سفارش. |
| S31-W06-T24 | [#45](https://github.com/ostaddehdari/CryptoSniper/issues/45) | آماده‌سازی نسخه اصلاحی و استقرار | تجمیع تغییرات و ساخت release مشخص، بررسی سازگاری، آماده‌سازی استقرار و rollback؛ اجرای استقرار منوط به T25–T27 است. |
| S31-W06-T25 | [#46](https://github.com/ostaddehdari/CryptoSniper/issues/46) | آزمون واحد کامل | تست قرارداد شش صرافی، نرمال‌سازی، candle bucketing، precision، persistence، retry و خطاهای داده؛ بدون سفارش واقعی. |
| S31-W06-T26 | [#47](https://github.com/ostaddehdari/CryptoSniper/issues/47) | آزمون یکپارچه | آزمون API، DB، داده cache، تغییر بازار، نمودار زنده و regression با fixture؛ ثبت خروجی اجرای واقعی CI. |
| S31-W06-T27 | [#48](https://github.com/ostaddehdari/CryptoSniper/issues/48) | آزمون رابط کاربری | تست موبایل/دسکتاپ، مقیاس Spot، سطوح، زوم، crosshair، تغییر بازار و حالت قطعی/بدون داده. |
| S31-W06-T28 | [#49](https://github.com/ostaddehdari/CryptoSniper/issues/49) | پذیرش نهایی و استقرار نسخه آزموده‌شده | فقط پس از T25–T27 موفق؛ استقرار SHA دقیق از مسیر Runner مجاز، حفظ داده و Live خاموش، health/readiness و smoke بیرونی، ثبت مدرک و امکان rollback. |
