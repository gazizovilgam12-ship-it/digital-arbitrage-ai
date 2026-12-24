import time

# Лимиты риска. Бот их только читает и сам не меняет.
MAX_POSITIONS = 2          # максимум одновременных позиций
DAILY_LOSS_PCT = 0.02      # дневной убыток 2% от эквити
MAX_DRAWDOWN_PCT = 0.05    # просадка 5% от пика
LOSS_STREAK_MAX = 3        # столько убытков подряд запускают паузу
LOSS_PAUSE_SEC = 4 * 3600  # пауза после серии убытков


def check_entry(state, equity):
    """Можно ли открывать новую позицию. Возвращает (можно, причина)."""
    if equity is None or equity <= 0:
        return False, "нет данных о балансе"

    open_n = sum(1 for p in state['positions'].values() if p['in_position'])
    if open_n >= MAX_POSITIONS:
        return False, f"открыто позиций: {open_n} (максимум {MAX_POSITIONS})"

    daily = state.get('daily_profit', 0.0)
    day_start_eq = equity - daily
    if day_start_eq > 0 and daily <= -DAILY_LOSS_PCT * day_start_eq:
        return False, (f"дневной убыток {daily:+.2f} достиг лимита "
                       f"{DAILY_LOSS_PCT * 100:.0f}%, входы до 21:00 МСК")

    total = state.get('total_profit', 0.0)
    peak = max(state.get('peak_profit', 0.0), total)
    peak_eq = (equity - total) + peak
    if peak_eq > 0 and (peak - total) / peak_eq >= MAX_DRAWDOWN_PCT:
        dd = (peak - total) / peak_eq * 100
        return False, f"просадка {dd:.1f}% от пика, лимит {MAX_DRAWDOWN_PCT * 100:.0f}%"

    if state.get('loss_streak', 0) >= LOSS_STREAK_MAX:
        left = LOSS_PAUSE_SEC - (time.time() - state.get('last_trade_ts', 0))
        if left > 0:
            return False, (f"{state['loss_streak']} убытка подряд, "
                           f"пауза ещё {int(left // 60)} мин")

    return True, ""


# END risk.py
