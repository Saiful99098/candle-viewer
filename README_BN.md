# Candle Viewer — অনলাইনে দেখার নিয়ম

এই ভিউয়ার শুধু ডেটাবেজ থেকে candle পড়ে, কিছু লেখে না। বট যেমন চলছে তেমনই চলবে।

## ১. GitHub-এ পাঠাও

১. GitHub-এ নতুন repo বানাও, নাম: `candle-viewer`
২. এই ফোল্ডারের ৪টা ফাইল (`view_candles.py`, `requirements.txt`, `render.yaml`, `README_BN.md`) ওই repo-তে push করো
৩. `.env` বা `DATABASE_URL` — কিছুই GitHub-এ দিও না

## ২. Render-এ চালু করো

১. Render Dashboard → **New +** → **Web Service** → `candle-viewer` repo বেছে নাও
২. নাম দাও: `blue-fish-candle-viewer`, Region: Singapore, Plan: **Free**
৩. **Environment**-এ যাও → **Add Environment Variable**
   - Key: `DATABASE_URL`
   - Value: Render Dashboard → `littlematrix-db` → Info → **External Database URL** (পুরোটা, কাউকে পাঠিও না)
৪. **Create Web Service** চাপো — ২-৩ মিনিটে deploy হবে
৫. উপরে যে URL দেবে, সেটাই তোমার ভিউয়ার:
   `https://blue-fish-candle-viewer.onrender.com/`

## ৩. ব্যবহার

- পেজ খুলে search box-এ asset-এর নাম লিখো (যেমন EURUSD) — নিচে list আসবে, বেছে নাও; অথবা Quick chip-এ চাপ দাও। date দাও → পুরো দিনের candle টেবিল + চার্ট আসবে (ঢাকা সময়)
- **Auto-refresh:** আজকের date হলে প্রতি ১০ সেকেন্ডে নিজে নিজে শুধু নতুন candle আনবে (পুরো দিন আবার download হয় না) — reload করতে হবে না। বন্ধ করতে চাইলে Auto-refresh টিক চিহ্ন তুলে দাও
- **LIVE badge:** last candle ২ মিনিটের মধ্যে হলে সবুজ LIVE দেখাবে, পুরনো হলে STALE/DELAYED দেখাবে (কত মিনিট আগের সেটাও লেখা থাকবে)
- **CANDLE CHART:** লাইন চার্টের বদলে এখন আসল candlestick চার্ট — সবুজ/লাল candle, wick সহ। উপরে 1m / 5m / 15m / 1h বাটন আছে — পুরো দিন দেখতে 15m বা 1h ভালো, 1m-এ প্রতিটা মিনিটের candle দেখাবে (নিচের টেবিল সবসময় 1-min candle-ই দেখায়)। **Timeframe মনে থাকে:** 1m বেছে নিলে refresh বা পেজ reload করলেও 1m-ই থাকবে, 15m-এ ফিরে যাবে না
- **ZOOM:** চার্টের উপরে mouse wheel ঘোরালে zoom in/out হবে (cursor যেখানে সেখানেই zoom হবে), চার্ট ধরে টানলে (drag) ডানে-বামে সরানো যাবে। ফোনে **+ / −** বাটন চাপলে zoom হবে, **Full day** চাপলে আবার পুরো দিন দেখাবে। নতুন candle আসলে zoom আর reset হয় না — live edge-এ থাকলে view নিজে নিজে ডানে সরে যাবে যাতে latest candle দেখা যায়, আর পুরনো candle দেখতে থাকলে view যেখানে ছিল সেখানেই থাকবে
- **Header:** উপরে asset-এর নাম বড় করে, live price বড় করে, আর দিনের open থেকে কত % বদলেছে (সবুজ/লাল) দেখাবে। পাশে ওই asset-এর payout % ও দেখাবে
- **Clean chart:** চার্টে শুধু candle — কোনো EMA/RSI লাইন বা marker নেই, যাতে Quotex-এর মতো পরিষ্কার দেখায়
- **Gap লাল চিহ্ন:** যেখানে candle missing, চার্টে লাল band আর টেবিলে লাল GAP row দেখাবে
- **COMPARE:** সর্বোচ্চ ৩টা asset বেছে একসাথে compare করো — normalized % change লাইন (১০০ থেকে শুরু), legend-এ প্রতিটার % change লেখা থাকবে
- **Download:** টেবিলের উপরে ⬇ JSON / ⬇ CSV বাটন — বর্তমান asset+date-র ডেটা ডাউনলোড হবে। চার্টের ⬇ PNG বাটন — চার্টের ছবি (PNG) ডাউনলোড হবে
- **LIVE candle (Fix 11):** বট live tick পাঠালে প্রতি সেকেন্ডে আপডেট হওয়া forming candle চার্টে দেখাবে (dashed outline + LIVE লেখা), সাথে চার্টের উপরে বড় করে countdown — candle close হতে কত সেকেন্ড বাকি, আর ১০ সেকেন্ড tick না আসলে STALE লেখা। বট এখনো tick না পাঠালে ভিউয়ার আগের মতোই চলবে — live candle শুধু লুকানো থাকবে
- **নতুন (২০২৬-১২-০১ আপগ্রেড):** glass theme (গাঢ় কালো + emerald accent, frosted glass card), উপরে live ticker tape (top payout asset), বড় live price — tick এলে সবুজ/লাল flash করবে, পাশে "last tick Xs ago" দেখাবে। টেবিলে প্রথমে শেষ ৫০টা row দেখাবে, "Show all" চাপলে পুরো দিন। Date-এর পাশে আগের/পরের দিনের বোতাম (manual date input-ও আছে — ২০-২৫ দিন পেছনে যেতে date টাইপ করো)। ☆ চাপলে asset favorite-এ pin হবে, আর শেষ দেখা asset মনে থাকবে — পরেরবার খুললেই সেটা আসবে। Search-এ "90%+ only" টিক দিলে শুধু ৯০%+ payout-এর asset দেখাবে। চার্টে LITTLE MATRIX watermark, hover করলে crosshair + ওই candle-এর O/H/L/C দেখাবে, চার্টের নিচে ২৪ ঘণ্টার win% heatmap + chart-এ best-time (≥৮৫%) dot। চার্ট fullscreen বোতাম, forming candle-এর গোল countdown ring, আর দিনের progress bar। API-ও gzip হয় আর bot status/payout cache হয়, তাই loading আগের চেয়ে অনেক fast
- আরও API: `/api/best_times?asset=...&days=5`, `/api/signals?asset=...&date=...&days=5&pct=70`, `/api/payouts`, `/api/live_tick?asset=...`, `/api/bot_status`, `/api/assets`, `/api/ticker`, `/api/candles?asset=...&date=...&since=HH:MM` (শুধু নতুন candle)

## ৪. পাসওয়ার্ড সুরক্ষা (ঐচ্ছিক)

ভিউয়ার এখন সবার জন্য খোলা। চাইলে পাসওয়ার্ড দিতে পারো — তাহলে পেজ আর API খুলতে পাসওয়ার্ড লাগবে:

১. Render Dashboard → `blue-fish-candle-viewer` সার্ভিস → **Environment**
২. **Add Environment Variable** — Key: `VIEWER_PASSWORD`, Value: তোমার পছন্দের পাসওয়ার্ড (যেকোনো একটা দাও, কাউকে পাঠিও না)
৩. Save করলেই সার্ভিস restart হবে — এরপর লিংক খুললে ব্রাউজার username/password চাইবে (username যেকোনো কিছু, password তোমার দেওয়া `VIEWER_PASSWORD`)
৪. পাসওয়ার্ড সরাতে চাইলে Render থেকে `VIEWER_PASSWORD` variable-টা delete করো — আবার খোলা হয়ে যাবে

মনে রাখো: পাসওয়ার্ড কোডে বা GitHub-এ কখনো লিখো না — শুধু Render-এর Environment Variable-এ দাও।

## মনে রাখো

- সার্ভার এখন threaded — একসাথে অনেক request আসলেও পেজ আটকে যাবে না; ডেটাবেজ কানেকশন ছিঁড়ে গেলে নিজে reconnect করে নেবে, আর API সবসময় JSON উত্তর দেবে (আগে মাঝে মাঝে 502 / "Could not load candles" আসতো)
- Free plan-এ ১৫ মিনিট কেউ না খুললে সার্ভিস ঘুমিয়ে যায় — লিংক খুললেই আবার জেগে উঠবে, ২০-৩০ সেকেন্ড লাগতে পারে
- এই লিংক যার কাছে থাকবে, সে-ই candle ডেটা দেখতে পারবে — এতে শুধু বাজারের ডেটা আছে, কোনো পাসওয়ার্ড নেই
- PC-তে লোকালভাবে চালাতে চাইলে: `export DATABASE_URL="postgres://..."` দিয়ে `python view_candles.py` চালাও, তারপর http://127.0.0.1:8001/ খোলো
