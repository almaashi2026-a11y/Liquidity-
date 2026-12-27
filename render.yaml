services:
  - type: web
    name: penny-inflow-telegram-bot
    runtime: python
    plan: free
    buildCommand: pip install -r requirements.txt
    startCommand: python app.py
    healthCheckPath: /health
    envVars:
      - key: ALPACA_FEED
        value: iex
      - key: PENNY_MIN_PRICE
        value: "0.15"
      - key: PENNY_MAX_PRICE
        value: "5.00"
      - key: PENNY_MIN_DAY_VOL
        value: "500000"
      - key: PENNY_MIN_CHG_PCT
        value: "8.0"
      - key: MIN_LIQ_IN_USD
        value: "150000"
      - key: MIN_RVOL
        value: "2.0"
      - key: MIN_BUY_RATIO
        value: "0.62"
      - key: REQUIRE_ABOVE_VWAP
        value: "true"
      - key: POLL_INTERVAL_SEC
        value: "60"
      - key: ALERT_COOLDOWN_SEC
        value: "900"
      - key: APCA_API_KEY_ID
        sync: false
      - key: APCA_API_SECRET_KEY
        sync: false
      - key: TELEGRAM_BOT_TOKEN
        sync: false
      - key: TELEGRAM_CHAT_ID
        sync: false
      - key: ADMIN_TOKEN
        sync: false
      - key: BOTTOM_4H_INTERVAL_SEC
        value: "1800"
      - key: BOTTOM_4H_MAX_SYMBOLS
        value: "300"
      - key: BOTTOM_4H_MIN_SCORE
        value: "65"
      - key: BOTTOM_4H_OUTSIDE_MARKET
        value: "true"
      - key: BOTTOM_4H_OUTSIDE_INTERVAL_SEC
        value: "3600"
      - key: BOTTOM_4H_OUTSIDE_COOLDOWN_SEC
        value: "43200"
