def _fetch_alpaca_bars_5m(symbols: List[str], limit: int = BARS_LIMIT) -> Dict[str, List[Bar5m]]:
    headers = _alpaca_headers()
    if not symbols:
        return {}

    feed = os.getenv("ALPACA_DATA_FEED", "iex").strip() or "iex"
    out: Dict[str, List[Bar5m]] = {}
    batch_size = int(os.getenv("BARS_BATCH_SIZE", "50"))

    for i in range(0, len(symbols), batch_size):
        batch = symbols[i : i + batch_size]
        params = urllib.parse.urlencode({
            "symbols": ",".join(batch),
            "timeframe": "5Min",
            "limit": str(limit),
            "adjustment": "raw",
            "feed": feed,
        })
        payload = _http_get_json(
            f"https://data.alpaca.markets/v2/stocks/bars?{params}",
            headers,
            timeout=25,
        )
        if not isinstance(payload, dict):
            continue

        bars_map = payload.get("bars") or {}
        for sym, rows in bars_map.items():
            parsed: List[Bar5m] = []
            for r in rows or []:
                ts = str(r.get("t", ""))
                session_date = ts[:10] if len(ts) >= 10 else None
                parsed.append(
                    Bar5m(
                        open=float(r.get("o", 0.0)),
                        high=float(r.get("h", 0.0)),
                        low=float(r.get("l", 0.0)),
                        close=float(r.get("c", 0.0)),
                        volume=float(r.get("v", 0.0)),
                        session_date=session_date,
                    )
                )
            if parsed:
                out[sym.upper()] = parsed

    if not out:
        print("[app.bars] 5Min empty; trying 1Day fallback for closed market")
        for i in range(0, len(symbols), batch_size):
            batch = symbols[i : i + batch_size]
            params = urllib.parse.urlencode({
                "symbols": ",".join(batch),
                "timeframe": "1Day",
                "limit": str(max(limit, 25)),
                "adjustment": "raw",
                "feed": feed,
            })
            payload = _http_get_json(
                f"https://data.alpaca.markets/v2/stocks/bars?{params}",
                headers,
                timeout=25,
            )
            if not isinstance(payload, dict):
                continue

            bars_map = payload.get("bars") or {}
            for sym, rows in bars_map.items():
                parsed: List[Bar5m] = []
                for r in rows or []:
                    ts = str(r.get("t", ""))
                    session_date = ts[:10] if len(ts) >= 10 else None
                    parsed.append(
                        Bar5m(
                            open=float(r.get("o", 0.0)),
                            high=float(r.get("h", 0.0)),
                            low=float(r.get("l", 0.0)),
                            close=float(r.get("c", 0.0)),
                            volume=float(r.get("v", 0.0)),
                            session_date=session_date,
                        )
                    )
                if parsed:
                    out[sym.upper()] = parsed

    print(f"[app.bars] loaded bars for {len(out)} symbols")
    return out
