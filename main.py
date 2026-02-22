import os
import json
import time
import threading
import requests
from typing import Dict, Any, List, Tuple

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
DATA_FILE = "data.json"

COINGECKO_SIMPLE = "https://api.coingecko.com/api/v3/simple/price"
COINGECKO_LIST = "https://api.coingecko.com/api/v3/coins/list"

# --- storage ---
def load_data() -> Dict[str, Any]:
    if not os.path.exists(DATA_FILE):
        return {"users": {}, "cache": {"symbols": {}, "last_list_fetch": 0}}
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_data(data: Dict[str, Any]) -> None:
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

data = load_data()

def ensure_user(uid: str) -> Dict[str, Any]:
    users = data.setdefault("users", {})
    if uid not in users:
        users[uid] = {
            "favorites": ["bitcoin", "ethereum"],
            "alerts": [],  # list of {coin_id, direction, pct, base_price}
            "interval_sec": 300,
            "state": None,  # for text input flows
        }
        save_data(data)
    return users[uid]

# --- coingecko helpers ---
def refresh_symbol_cache_if_needed() -> None:
    # обновляем список монет редко, чтобы не мучить API
    now = int(time.time())
    last = data.setdefault("cache", {}).setdefault("last_list_fetch", 0)
    if now - last < 24 * 3600 and data["cache"].get("symbols"):
        return

    resp = requests.get(COINGECKO_LIST, timeout=20)
    resp.raise_for_status()
    coins = resp.json()  # [{id, symbol, name}, ...]

    sym_map = {}
    name_map = {}
    for c in coins:
        sym = (c.get("symbol") or "").lower().strip()
        name = (c.get("name") or "").lower().strip()
        cid = (c.get("id") or "").strip()
        if not cid:
            continue
        if sym:
            sym_map[sym] = cid
        if name:
            name_map[name] = cid

    data["cache"]["symbols"] = {"sym": sym_map, "name": name_map}
    data["cache"]["last_list_fetch"] = now
    save_data(data)

def normalize_to_coin_id(text: str) -> str:
    t = (text or "").lower().strip()
    if not t:
        return ""
    refresh_symbol_cache_if_needed()
    sym = data["cache"]["symbols"]["sym"]
    name = data["cache"]["symbols"]["name"]

    # если уже coin_id (часто выглядит как "bitcoin", "the-open-network")
    if t in name.values() or "-" in t:
        return t

    # BTC -> bitcoin
    if t in sym:
        return sym[t]
    # "bitcoin" как имя
    if t in name:
        return name[t]
    return ""

def get_prices_usd(coin_ids: List[str]) -> Dict[str, float]:
    if not coin_ids:
        return {}
    ids = ",".join(sorted(set(coin_ids)))
    r = requests.get(
        COINGECKO_SIMPLE,
        params={"ids": ids, "vs_currencies": "usd"},
        timeout=20,
    )
    r.raise_for_status()
    j = r.json()
    out = {}
    for cid in coin_ids:
        v = j.get(cid, {}).get("usd")
        if isinstance(v, (int, float)):
            out[cid] = float(v)
    return out

# --- UI ---
def main_menu() -> InlineKeyboardMarkup:
    kb = [
        [InlineKeyboardButton("📈 Цены", callback_data="prices"),
         InlineKeyboardButton("⭐ Избранное", callback_data="fav")],
        [InlineKeyboardButton("🔔 Алерты", callback_data="alerts"),
         InlineKeyboardButton("⏱ Частота", callback_data="interval")],
        [InlineKeyboardButton("ℹ️ Помощь", callback_data="help")],
    ]
    return InlineKeyboardMarkup(kb)

def back_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="menu")]])

# --- bot handlers ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = str(update.effective_user.id)
    ensure_user(uid)
    await update.message.reply_text(
        "Я крипто-трекер 🤖\nВыбирай действие кнопками 👇",
        reply_markup=main_menu(),
    )

async def on_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_text("Меню 👇", reply_markup=main_menu())

async def show_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    txt = (
        "Команды:\n"
        "/start — меню\n\n"
        "Как добавить монету:\n"
        "⭐ Избранное → ➕ Добавить → напиши: BTC или ethereum или solana\n\n"
        "Алерт:\n"
        "🔔 Алерты → ➕ Добавить → выбери рост/падение → %\n"
    )
    await q.edit_message_text(txt, reply_markup=back_menu())

async def prices(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    fav = u["favorites"]
    prices = get_prices_usd(fav)

    if not prices:
        await q.edit_message_text("Нет данных по ценам. Попробуй позже.", reply_markup=back_menu())
        return

    lines = ["📈 Твои монеты (USD):"]
    for cid in fav:
        p = prices.get(cid)
        if p is None:
            lines.append(f"• {cid}: нет данных")
        else:
            lines.append(f"• {cid}: ${p:,.6f}".rstrip("0").rstrip("."))
    await q.edit_message_text("\n".join(lines), reply_markup=back_menu())

# --- favorites flows ---
async def fav_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    fav = u["favorites"]

    kb = [
        [InlineKeyboardButton("➕ Добавить", callback_data="fav_add"),
         InlineKeyboardButton("➖ Удалить", callback_data="fav_del")],
        [InlineKeyboardButton("⬅️ Назад", callback_data="menu")],
    ]
    txt = "⭐ Избранное:\n" + "\n".join([f"• {c}" for c in fav]) if fav else "⭐ Избранное пусто."
    await q.edit_message_text(txt, reply_markup=InlineKeyboardMarkup(kb))

async def fav_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    u["state"] = {"mode": "fav_add"}
    save_data(data)
    await q.edit_message_text("Напиши монету (пример: BTC или ethereum или solana):", reply_markup=back_menu())

async def fav_del(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    fav = u["favorites"]

    if not fav:
        await q.edit_message_text("Избранное пусто.", reply_markup=back_menu())
        return

    kb = [[InlineKeyboardButton(f"❌ {cid}", callback_data=f"fav_del_{cid}")] for cid in fav]
    kb.append([InlineKeyboardButton("⬅️ Назад", callback_data="fav")])
    await q.edit_message_text("Выбери, что удалить:", reply_markup=InlineKeyboardMarkup(kb))

async def fav_del_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    cid = q.data.replace("fav_del_", "", 1)
    if cid in u["favorites"]:
        u["favorites"].remove(cid)
        save_data(data)
    await q.edit_message_text(f"Удалил: {cid}", reply_markup=back_menu())

# --- alerts flows ---
async def alerts_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)

    kb = [
        [InlineKeyboardButton("➕ Добавить", callback_data="alert_add"),
         InlineKeyboardButton("🗑 Очистить", callback_data="alert_clear")],
        [InlineKeyboardButton("⬅️ Назад", callback_data="menu")],
    ]

    if not u["alerts"]:
        txt = "🔔 Алерты: нет."
    else:
        lines = ["🔔 Алерты:"]
        for a in u["alerts"]:
            lines.append(f"• {a['coin_id']} {a['direction']} {a['pct']}% (от ${a['base_price']})")
        txt = "\n".join(lines)

    await q.edit_message_text(txt, reply_markup=InlineKeyboardMarkup(kb))

async def alert_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    u["state"] = {"mode": "alert_coin"}
    save_data(data)
    await q.edit_message_text("Напиши монету для алерта (BTC / ethereum / solana):", reply_markup=back_menu())

async def alert_clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    u["alerts"] = []
    save_data(data)
    await q.edit_message_text("Все алерты очищены ✅", reply_markup=back_menu())

# --- interval ---
async def interval_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    cur = u["interval_sec"]

    kb = [
        [InlineKeyboardButton("1 мин", callback_data="int_60"),
         InlineKeyboardButton("5 мин", callback_data="int_300"),
         InlineKeyboardButton("15 мин", callback_data="int_900")],
        [InlineKeyboardButton("⬅️ Назад", callback_data="menu")],
    ]
    await q.edit_message_text(f"⏱ Частота проверки сейчас: {cur} сек.\nВыбери:", reply_markup=InlineKeyboardMarkup(kb))

async def set_interval(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    sec = int(q.data.replace("int_", "", 1))
    u["interval_sec"] = sec
    save_data(data)
    await q.edit_message_text(f"Готово ✅ Частота: {sec} сек.", reply_markup=back_menu())

# --- text input handler (states) ---
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = str(update.effective_user.id)
    u = ensure_user(uid)
    st = u.get("state")
    text = (update.message.text or "").strip()

    if not st:
        await update.message.reply_text("Выбирай кнопками 👇", reply_markup=main_menu())
        return

    mode = st.get("mode")

    if mode == "fav_add":
        cid = normalize_to_coin_id(text)
        if not cid:
            await update.message.reply_text("Не нашел монету. Попробуй: BTC или ethereum или solana.")
            return
        if cid not in u["favorites"]:
            u["favorites"].append(cid)
        u["state"] = None
        save_data(data)
        await update.message.reply_text(f"Добавил в избранное ✅ {cid}", reply_markup=main_menu())
        return

    if mode == "alert_coin":
        cid = normalize_to_coin_id(text)
        if not cid:
            await update.message.reply_text("Не нашел монету. Попробуй: BTC или ethereum или solana.")
            return
        # получаем текущую цену как базу
        p = get_prices_usd([cid]).get(cid)
        if p is None:
            await update.message.reply_text("Не смог получить цену. Попробуй позже.")
            return
        u["state"] = {"mode": "alert_dir", "coin_id": cid, "base_price": p}
        save_data(data)

        kb = [
            [InlineKeyboardButton("📈 Рост", callback_data="adir_up"),
             InlineKeyboardButton("📉 Падение", callback_data="adir_down")],
            [InlineKeyboardButton("⬅️ Назад", callback_data="alerts")],
        ]
        await update.message.reply_text(
            f"Выбери направление для {cid} (база: ${p:.6f}):",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if mode == "alert_pct":
        # ожидаем число процентов
        try:
            pct = float(text.replace(",", "."))
            if pct <= 0 or pct > 500:
                raise ValueError()
        except Exception:
            await update.message.reply_text("Введи процент числом, например: 3 или 7.5")
            return

        coin_id = st["coin_id"]
        direction = st["direction"]
        base_price = st["base_price"]
        u["alerts"].append({
            "coin_id": coin_id,
            "direction": direction,
            "pct": pct,
            "base_price": base_price,
        })
        u["state"] = None
        save_data(data)
        await update.message.reply_text("Алерт добавлен ✅", reply_markup=main_menu())
        return

    # fallback
    u["state"] = None
    save_data(data)
    await update.message.reply_text("Ок. Возвращаю в меню.", reply_markup=main_menu())

async def pick_alert_dir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    u = ensure_user(uid)
    st = u.get("state") or {}

    if st.get("mode") != "alert_dir":
        await q.edit_message_text("Сначала добавь алерт заново.", reply_markup=back_menu())
        return

    direction = "up" if q.data == "adir_up" else "down"
    st2 = {
        "mode": "alert_pct",
        "coin_id": st["coin_id"],
        "base_price": st["base_price"],
        "direction": direction,
    }
    u["state"] = st2
    save_data(data)
    await q.edit_message_text("Введи процент (например 3 или 7.5):", reply_markup=back_menu())

# --- background checker ---
def alert_loop(app: Application):
    while True:
        try:
            data_local = load_data()
            users = data_local.get("users", {})
            # соберем все coin_id для запросов разом
            all_ids = set()
            for u in users.values():
                for a in u.get("alerts", []):
                    all_ids.add(a["coin_id"])
            if all_ids:
                prices = get_prices_usd(list(all_ids))

                for uid, u in users.items():
                    interval = int(u.get("interval_sec", 300))
                    # проверяем алерты
                    new_alerts = []
                    for a in u.get("alerts", []):
                        cid = a["coin_id"]
                        cur = prices.get(cid)
                        if cur is None:
                            new_alerts.append(a)
                            continue
                        base = float(a["base_price"])
                        pct = float(a["pct"])
                        direction = a["direction"]

                        change = (cur - base) / base * 100.0
                        triggered = (change >= pct) if direction == "up" else (change <= -pct)

                        if triggered:
                            try:
                                app.bot.send_message(
                                    chat_id=int(uid),
                                    text=f"🔔 АЛЕРТ: {cid} сейчас ${cur:.6f}\nИзменение: {change:+.2f}% (база ${base})",
                                )
                            except Exception:
                                pass
                            # после срабатывания — удаляем алерт (можно поменять логику)
                        else:
                            new_alerts.append(a)

                    u["alerts"] = new_alerts
                    users[uid] = u

                data_local["users"] = users
                save_data(data_local)

            # спим минимальный интервал (чтобы всем хватало)
            min_interval = 60
            for u in users.values():
                min_interval = min(min_interval, int(u.get("interval_sec", 300)))
            time.sleep(max(30, min_interval))
        except Exception:
            time.sleep(10)

def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN env var is missing")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))

    app.add_handler(CallbackQueryHandler(on_menu, pattern="^menu$"))
    app.add_handler(CallbackQueryHandler(show_help, pattern="^help$"))

    app.add_handler(CallbackQueryHandler(prices, pattern="^prices$"))

    app.add_handler(CallbackQueryHandler(fav_menu, pattern="^fav$"))
    app.add_handler(CallbackQueryHandler(fav_add, pattern="^fav_add$"))
    app.add_handler(CallbackQueryHandler(fav_del, pattern="^fav_del$"))
    app.add_handler(CallbackQueryHandler(fav_del_pick, pattern="^fav_del_"))

    app.add_handler(CallbackQueryHandler(alerts_menu, pattern="^alerts$"))
    app.add_handler(CallbackQueryHandler(alert_add, pattern="^alert_add$"))
    app.add_handler(CallbackQueryHandler(alert_clear, pattern="^alert_clear$"))
    app.add_handler(CallbackQueryHandler(pick_alert_dir, pattern="^adir_"))

    app.add_handler(CallbackQueryHandler(interval_menu, pattern="^interval$"))
    app.add_handler(CallbackQueryHandler(set_interval, pattern="^int_"))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    # фон: проверка алертов
    t = threading.Thread(target=alert_loop, args=(app,), daemon=True)
    t.start()

    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
