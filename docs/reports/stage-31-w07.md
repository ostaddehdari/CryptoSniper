# S31-W07 — نامزد اصلاحیه

مبنای کد: شاخهٔ codex/s31-implementation پس از نصب تأییدشده W06 (df3af288f53f).
بازنگری ۱۳ deployment-center، ۲۵ تسک. کد اولیهٔ این نامزد شامل:
- یک ticker مشترک در shell با cadence دو ثانیه، cache و قفل refresh مشترک، وقفه هنگام خطا؛ polling تب فعال، نمودار incremental برای معامله دستی و معاملات؛ تاریخچه سیگنال همچنان کامل.
- قیمت فهرست بازارها از cache عمومی (بدون تضمین تازگی دوثانیه‌ای upstream برای تمام بازارها)، جلوگیری از پاسخ‌های نامرتبط حساب و بازار؛ نمایش PnL ناخالص Paper فقط با Position معتبر و Decimal.
- موجودی Spot USDT حساب انتخابی با تفکیک free/locked/total و زمان Snapshot؛ ویجت تتر در نمای کلی، بدون حذف داده حساب.
- TP4 اختیاری در TradePlan، migration افزایشی، چهار سهم به ترتیب ۱۰/۱۰/۱۰/۷۰ درصد با حفظ سهم‌های قبلی، ایجاد اهداف و trigger چهارم در دفتر Paper.
- Paper Market صرفاً Simulator، تأیید دستی طرح، تطبیق قیمت واقعی شبیه‌ساز در زمان صف، idempotency؛ هیچ write به provider واقعی.
- نمایش خطاهای 422 فیلدی و حفظ UUID فرم هنگام تکرار همان درخواست؛ علت تاریخی 422 بدون متن response هنوز مشخص نیست.

محدودیت‌ها: WS upstream هنوز تکمیل نشده؛ Live Spot Market در outbox و adapter نوبیتکس Limit-only است. پذیرش provider-محور، Read+Spot/no-withdraw و سند order/cancel/reconcile و operator review هنوز ثبت نشده‌اند. Live خاموش؛ این نامزد اقدام مالی واقعی انجام نمی‌دهد. قیمت cache و موجودی snapshot با زمان/قدیمی بودن نمایش داده می‌شود.

آزمون‌های افزوده: TP4 تا ایجاد چهار هدف در Paper، موجودی فقط حساب مالک، اجرای Paper Market و idempotency. پذیرش نهایی وابسته به CI واقعی با PostgreSQL/Redis، مرورگر و استقرار نسخهٔ SHA-pinned پس از کنترل‌های پذیرش است.

بررسی محلی: Ruff check/format، syntax JS، Django check و makemigrations --check موفق؛ ۳ آزمون واحد منتخب پاس. اتصال PostgreSQL محلی رد شد، پس آزمون‌های نیازمند DB/Redis و smoke واقعی باید CI اجرا شوند.

تطبیق خواندنی رسید نوبیتکس: بر مبنای مستند رسمی https://github.com/nobitex/docs-api/blob/master/source/includes/_market_trade.md ، فیلد market و created_at در رسیدهای ISO و مقدار price=market تفکیک شده‌اند. قیمت Limit جعل نمی‌شود؛ حجم و averagePrice واقعی خوانده می‌شوند. سه تست قرارداد منتخب پاس، شامل منع ارسال Market حتی در Sandbox تا پذیرش مستقل. عدم وجود taker_fee در قرارداد فعلی fetch_markets و عدم اثبات مجوز Spot/no-withdraw هنوز مانع اجرای واقعی است.
