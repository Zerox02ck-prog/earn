import os
import hmac
import hashlib
import json
import random
import asyncio
from typing import Optional, Literal
from datetime import datetime, timezone
from urllib.parse import parse_qsl

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, Bot
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

from database import users_col, withdrawals_col

notifications_col = users_col.database["notifications"]
tasks_col = users_col.database["tasks"]
task_claims_col = users_col.database["task_claims"]

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ================= CONFIG =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "8871131592:AAH3PZ8o35IuKizw68opowtsZ_KmLjkJ5sQ")
ADMIN_ID = int(os.getenv("ADMIN_ID", "6257497317"))
MINI_APP_URL = os.getenv("MINI_APP_URL", "https://zerox02ck-prog.github.io/earn/")

PAYOUT_CHANNEL_ID = os.getenv("PAYOUT_CHANNEL_ID", "@YourPayoutChannel")
FEEDBACK_CHANNEL = os.getenv("FEEDBACK_CHANNEL", "@YourFeedbackChannel")

AD_REWARD = 0.001
REF_BONUS = 0.02
MIN_WITHDRAW = 0.50
MIN_WITHDRAW_REFS = 3
AD_COOLDOWN_SECONDS = 20
PROVIDER_DAILY_LIMIT = 10

# $0.01 has maximum probability (92%)
SPIN_PRIZES = [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 1.00, 5.00]
SPIN_WEIGHTS = [92.0, 4.5, 1.8, 0.9, 0.45, 0.2, 0.1, 0.05]

bot = Bot(token=BOT_TOKEN)
TaskType = Literal["telegram_join", "facebook_follow", "youtube_subscribe", "custom_link"]

MILESTONE_TASKS = [
    {"id": "ref_10", "title": "Invite 10 Friends", "type": "ref", "target": 10, "reward": 0.05},
    {"id": "ref_20", "title": "Invite 20 Friends", "type": "ref", "target": 20, "reward": 0.10},
    {"id": "ref_50", "title": "Invite 50 Friends", "type": "ref", "target": 50, "reward": 0.50},
    {"id": "ads_100", "title": "Watch 100 Ads", "type": "ads", "target": 100, "reward": 0.01},
    {"id": "ads_500", "title": "Watch 500 Ads", "type": "ads", "target": 500, "reward": 0.05},
    {"id": "ads_1000", "title": "Watch 1000 Ads", "type": "ads", "target": 1000, "reward": 0.10},
]

# ================= MODELS =================
class AdRewardReq(BaseModel):
    provider: Optional[str] = "adsgram"


class ChannelVerifyReq(BaseModel):
    channel_username: str


class WithdrawReq(BaseModel):
    method: str
    amount: float
    address: str


class BalanceAdjustReq(BaseModel):
    user_id: int
    amount: float
    reason: str = "Admin adjustment"


class BroadcastReq(BaseModel):
    message: str


class TaskCreateReq(BaseModel):
    title: str
    task_type: TaskType
    url: str
    reward: float = 0.10
    channel_username: Optional[str] = None
    wait_seconds: int = 5


class TaskClaimReq(BaseModel):
    task_id: str


class AdminUserLookupReq(BaseModel):
    user_id: int


class AdminUserNotifyReq(BaseModel):
    user_id: int
    message: str

class MilestoneClaimReq(BaseModel):
    milestone_id: str

# ================= HELPERS =================
def today_str_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def mask_user_display(name: str, user_id: int) -> str:
    clean = (name or "User").strip()
    prefix = clean[:2] if len(clean) >= 2 else clean
    uid_str = str(user_id)
    tail = uid_str[-4:] if len(uid_str) >= 4 else uid_str
    return f"{prefix}*** (***{tail})"


def daily_spins_left(user: dict) -> int:
    return 0 if user.get("last_spin_date") == today_str_utc() else 1


async def push_notification(user_id: int, title: str, message: str):
    await notifications_col.insert_one({
        "user_id": int(user_id),
        "title": title,
        "message": message,
        "created_at": datetime.now(timezone.utc),
        "read": False,
    })


async def send_tg_message(chat_id, text: str, reply_markup=None, parse_mode: str = "HTML"):
    if not chat_id:
        return
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
    except Exception as e:
        print(f"TG send error ({chat_id}): {e}")


async def process_withdrawal_approval(wd_id: str) -> tuple[bool, str]:
    try:
        oid = ObjectId(wd_id)
    except InvalidId:
        return False, "Invalid withdrawal ID."

    wd = await withdrawals_col.find_one({"_id": oid})
    if not wd or wd.get("status") != "pending":
        return False, "Pending request not found."

    user_id = int(wd["user_id"])
    amount = float(wd["amount"])
    method = wd.get("method", "Crypto")
    address = wd.get("address", "")
    user_name = wd.get("user_name", "User")

    await withdrawals_col.update_one(
        {"_id": oid},
        {"$set": {"status": "approved", "processed_at": datetime.now(timezone.utc), "updated_at": datetime.now(timezone.utc)}},
    )
    await users_col.update_one(
        {"_id": user_id},
        {"$inc": {"total_withdrawn": amount, "pending_withdrawal": -amount}},
    )

    masked = mask_user_display(user_name, user_id)
    payout_body = (
        f"👤 User: <b>{masked}</b>\n"
        f"⏳ Status: <b>SUCCESS</b>\n"
        f"💳 Method: <b>{method}</b>\n"
        f"💵 Amount: <b>${amount:.2f}</b>\n"
        f"🆔 Request ID: <code>{wd_id}</code>"
    )

    await push_notification(user_id, "Withdrawal Approved", f"${amount:.2f} via {method} has been sent.")

    await send_tg_message(
        user_id,
        f"✅ <b>Withdrawal Approved!</b>\n\n"
        f"{payout_body}\n"
        f"📬 Address: <code>{address}</code>\n\n"
        f"Your payment has been sent.\n"
        f"💬 Leave feedback: {FEEDBACK_CHANNEL}",
    )
    await send_tg_message(
        PAYOUT_CHANNEL_ID,
        f"✅ <b>Withdrawal Paid</b>\n\n{payout_body}",
    )
    return True, f"Approved ${amount:.2f} for user {user_id}."


async def process_withdrawal_rejection(wd_id: str) -> tuple[bool, str]:
    try:
        oid = ObjectId(wd_id)
    except InvalidId:
        return False, "Invalid withdrawal ID."

    wd = await withdrawals_col.find_one({"_id": oid})
    if not wd or wd.get("status") != "pending":
        return False, "Pending request not found."

    user_id = int(wd["user_id"])
    amount = float(wd["amount"])
    method = wd.get("method", "Crypto")
    user_name = wd.get("user_name", "User")

    await withdrawals_col.update_one(
        {"_id": oid},
        {"$set": {"status": "rejected", "processed_at": datetime.now(timezone.utc), "updated_at": datetime.now(timezone.utc)}},
    )
    await users_col.update_one(
        {"_id": user_id},
        {"$inc": {"balance": amount, "pending_withdrawal": -amount}},
    )

    masked = mask_user_display(user_name, user_id)
    await push_notification(user_id, "Withdrawal Rejected", f"${amount:.2f} has been refunded to your balance.")
    await send_tg_message(
        user_id,
        f"❌ <b>Withdrawal Rejected</b>\n\n"
        f"👤 User: <b>{masked}</b>\n"
        f"📌 Status: <b>REJECTED (Refunded)</b>\n"
        f"💳 Method: <b>{method}</b>\n"
        f"💵 Amount: <b>${amount:.2f}</b>\n"
        f"🧾 Request ID: <code>{wd_id}</code>\n\n"
        f"The amount has been refunded back to your balance.",
    )
    return True, f"Rejected & refunded ${amount:.2f} to user {user_id}."


# ================= TELEGRAM BOT HANDLERS =================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    ref_link = f"https://t.me/EarnXInstant_bot/app?startapp={user_id}"
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 Open EarnX Mini App", web_app=WebAppInfo(url=MINI_APP_URL))],
        [InlineKeyboardButton("👥 Invite Friends", url=f"https://t.me/share/url?url={ref_link}&text=Join%20EarnX!")]
    ])
    await update.message.reply_text(
        "Welcome to *EarnX*! Tap below to open the Mini App and start earning.",
        reply_markup=keyboard,
        parse_mode="Markdown",
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🛡️ Open Admin Panel", web_app=WebAppInfo(url=f"{MINI_APP_URL}admin.html"))]
    ])
    await update.message.reply_text("EarnX Admin Dashboard:", reply_markup=keyboard)


async def withdrawals_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    cursor = withdrawals_col.find({"status": "pending"}).sort("created_at", -1).limit(10)
    items = await cursor.to_list(length=10)
    if not items:
        await update.message.reply_text("✅ Pending withdrawal requests නැහැ.")
        return

    lines = ["💸 *Pending Withdrawals:*\n"]
    for w in items:
        wid = str(w["_id"])
        lines.append(
            f"• ID: `{wid}`\n"
            f"  User: `{w['user_id']}` | *${float(w['amount']):.2f}* ({w['method']})\n"
            f"  Addr: `{w['address']}`\n"
            f"  `/approve {wid}` | `/reject {wid}`\n"
        )
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def approve_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: `/approve <withdrawal_id>`", parse_mode="Markdown")
        return
    ok, msg = await process_withdrawal_approval(context.args[0].strip())
    await update.message.reply_text(f"{'✅' if ok else '❌'} {msg}")


async def reject_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: `/reject <withdrawal_id>`", parse_mode="Markdown")
        return
    ok, msg = await process_withdrawal_rejection(context.args[0].strip())
    await update.message.reply_text(f"{'↩️' if ok else '❌'} {msg}")


async def handle_withdrawal_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized!", show_alert=True)
        return

    data = query.data or ""
    parts = data.split("_", 2)
    if len(parts) != 3:
        return

    action, wd_id = parts[1], parts[2]
    if action == "approve":
        ok, msg = await process_withdrawal_approval(wd_id)
        suffix = "\n\n✅ APPROVED & MARKED SENT" if ok else f"\n\n⚠️ {msg}"
        await query.edit_message_text(query.message.text + suffix)
    elif action == "reject":
        ok, msg = await process_withdrawal_rejection(wd_id)
        suffix = "\n\n❌ REJECTED & REFUNDED" if ok else f"\n\n⚠️ {msg}"
        await query.edit_message_text(query.message.text + suffix)


@app.on_event("startup")
async def start_bot_polling():
    tg_app = Application.builder().token(BOT_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start_cmd))
    tg_app.add_handler(CommandHandler("withdrawals", withdrawals_cmd))
    tg_app.add_handler(CommandHandler("approve", approve_cmd))
    tg_app.add_handler(CommandHandler("reject", reject_cmd))
    tg_app.add_handler(CommandHandler("admin", admin_cmd))
    tg_app.add_handler(CallbackQueryHandler(handle_withdrawal_buttons, pattern="^wd_(approve|reject)_"))

    await tg_app.initialize()
    await tg_app.start()
    asyncio.create_task(tg_app.updater.start_polling(drop_pending_updates=True))
    app.state.tg_app = tg_app


@app.on_event("shutdown")
async def stop_bot_polling():
    tg_app = getattr(app.state, "tg_app", None)
    if tg_app:
        await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()


# ================= AUTH =================
def verify_telegram_data(init_data: str) -> dict:
    try:
        parsed_data = dict(parse_qsl(init_data))
        if "hash" not in parsed_data:
            raise ValueError("Missing hash")
        received_hash = parsed_data.pop("hash")
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed_data.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calculated_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()

        if calculated_hash != received_hash:
            raise ValueError("Invalid hash")

        user_data = json.loads(parsed_data.get("user", "{}"))
        user_data["start_param"] = parsed_data.get("start_param")
        return user_data
    except Exception as e:
        raise HTTPException(status_code=403, detail=f"Auth failed: {str(e)}")


def verify_admin(authorization: str):
    tg_user = verify_telegram_data(authorization)
    if int(tg_user["id"]) != ADMIN_ID:
        raise HTTPException(status_code=403, detail="Admin access required")
    return tg_user


# ================= USER APIs =================
@app.post("/api/init")
async def init_user(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])
    first_name = tg_user.get("first_name", "User")
    start_param = tg_user.get("start_param")

    user = await users_col.find_one({"_id": user_id})
    today = today_str_utc()

    if not user:
        referred_by = None
        if start_param and start_param.isdigit() and int(start_param) != user_id:
            ref_id = int(start_param)
            ref_user = await users_col.find_one({"_id": ref_id})
            if ref_user:
                referred_by = ref_id
                await users_col.update_one(
                    {"_id": ref_id},
                    {"$inc": {"balance": REF_BONUS, "ref_count": 1, "ref_earned": REF_BONUS}},
                )
                await push_notification(
                    ref_id,
                    "New Referral",
                    f"{first_name} joined using your link! +${REF_BONUS:.2f}",
                )

        user = {
            "_id": user_id,
            "name": first_name,
            "balance": 0.0,
            "streak": 0,
            "last_checkin": None,
            "ads_watched_today": 0,
            "adsgram_watched_today": 0,
            "monetag_watched_today": 0,
            "ads_watched_total": 0,
            "last_ad_date": today,
            "last_spin_date": None,
            "spins_left": 1,
            "joined_channels": [],
            "referred_by": referred_by,
            "ref_count": 0,
            "ref_earned": 0.0,
            "total_withdrawn": 0.0,
            "pending_withdrawal": 0.0,
            "claimed_milestones": [],
        }
        await users_col.insert_one(user)
    else:
        updates = {}
        if user.get("last_ad_date") != today:
            updates["ads_watched_today"] = 0
            updates["adsgram_watched_today"] = 0
            updates["monetag_watched_today"] = 0
            updates["last_ad_date"] = today
        else:
            if "adsgram_watched_today" not in user:
                updates["adsgram_watched_today"] = 0
            if "monetag_watched_today" not in user:
                updates["monetag_watched_today"] = 0
        if "ads_watched_total" not in user:
            updates["ads_watched_total"] = int(user.get("ads_watched_today", 0) or 0)

        merged_user = {**user, **updates}
        updates["spins_left"] = daily_spins_left(merged_user)
        updates["name"] = first_name

        await users_col.update_one({"_id": user_id}, {"$set": updates})
        user.update(updates)

    return user


@app.post("/api/notifications")
async def get_notifications(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])

    cursor = notifications_col.find({"user_id": user_id}).sort("created_at", -1).limit(20)
    items = []
    async for doc in cursor:
        created = doc.get("created_at")
        items.append({
            "id": str(doc["_id"]),
            "title": doc.get("title", "Update"),
            "message": doc.get("message", ""),
            "time": created.strftime("%H:%M") if created else "",
            "unread": not bool(doc.get("read", False)),
        })

    await notifications_col.update_many(
        {"user_id": user_id, "read": False},
        {"$set": {"read": True}},
    )
    return {"notifications": items}


@app.post("/api/notifications/clear")
async def clear_notifications(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])
    result = await notifications_col.delete_many({"user_id": user_id})
    return {"status": "cleared", "deleted_count": result.deleted_count}


@app.post("/api/checkin")
async def daily_checkin(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])
    user = await users_col.find_one({"_id": user_id})
    today = today_str_utc()

    if user.get("last_checkin") == today:
        raise HTTPException(status_code=400, detail="Already claimed today!")

    rewards = [0.001, 0.003, 0.005, 0.008, 0.01, 0.02, 0.02]
    current_streak = int(user.get("streak", 0) or 0)
    reward = rewards[current_streak % 7]
    new_streak = (current_streak % 7) + 1

    await users_col.update_one(
        {"_id": user_id},
        {"$inc": {"balance": reward}, "$set": {"streak": new_streak, "last_checkin": today}},
    )
    await push_notification(user_id, "Daily Check-in", f"Claimed +${reward:.3f} streak bonus!")
    return {"reward": reward, "new_streak": new_streak}

@app.post("/api/ad-reward")
async def ad_reward(authorization: str = Header(...), req: Optional[AdRewardReq] = None):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])
    user = await users_col.find_one({"_id": user_id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    provider = (req.provider if req and req.provider else "adsgram").lower()
    if provider not in ("adsgram", "monetag"):
        raise HTTPException(status_code=400, detail="Invalid ad provider")

    provider_field = "adsgram_watched_today" if provider == "adsgram" else "monetag_watched_today"
    provider_label = "AdsGram" if provider == "adsgram" else "Monetag"

    now = datetime.now(timezone.utc)
    today = today_str_utc()
    is_new_day = user.get("last_ad_date") != today
    provider_today = 0 if is_new_day else int(user.get(provider_field, 0) or 0)

    if provider_today >= PROVIDER_DAILY_LIMIT:
        raise HTTPException(
            status_code=400,
            detail=f"{provider_label} daily limit reached ({PROVIDER_DAILY_LIMIT}/{PROVIDER_DAILY_LIMIT})",
        )

    last_reward_at = user.get("last_ad_reward_at")
    if isinstance(last_reward_at, datetime):
        if last_reward_at.tzinfo is None:
            last_reward_at = last_reward_at.replace(tzinfo=timezone.utc)
        elapsed = (now - last_reward_at).total_seconds()
        if elapsed < AD_COOLDOWN_SECONDS:
            remaining = int(AD_COOLDOWN_SECONDS - elapsed) + 1
            raise HTTPException(
                status_code=429,
                detail=f"Please wait {remaining}s before claiming another ad reward.",
            )

    if is_new_day:
        await users_col.update_one(
            {"_id": user_id},
            {
                "$inc": {"balance": AD_REWARD, "ads_watched_total": 1},
                "$set": {
                    "last_ad_date": today,
                    "last_ad_reward_at": now,
                    "ads_watched_today": 1,
                    "adsgram_watched_today": 1 if provider == "adsgram" else 0,
                    "monetag_watched_today": 1 if provider == "monetag" else 0,
                },
            },
        )
    else:
        await users_col.update_one(
            {"_id": user_id},
            {
                "$inc": {
                    "balance": AD_REWARD,
                    "ads_watched_today": 1,
                    "ads_watched_total": 1,
                    provider_field: 1,
                },
                "$set": {"last_ad_date": today, "last_ad_reward_at": now},
            },
        )

    updated_user = await users_col.find_one({"_id": user_id})
    await push_notification(
        user_id,
        "Ad Reward",
        f"Earned +${AD_REWARD:.3f} from {provider_label} ad.",
    )

    return {
        "reward": AD_REWARD,
        "provider": provider,
        "adsgram_watched_today": updated_user.get("adsgram_watched_today", 0),
        "monetag_watched_today": updated_user.get("monetag_watched_today", 0),
        "ads_watched_today": updated_user.get("ads_watched_today", 0),
        "spins_left": daily_spins_left(updated_user),
    }


@app.post("/api/verify-channel")
async def verify_channel(authorization: str = Header(...), req: ChannelVerifyReq = ...):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])
    user = await users_col.find_one({"_id": user_id})

    if req.channel_username in user.get("joined_channels", []):
        raise HTTPException(status_code=400, detail="Already claimed this channel!")

    try:
        member = await bot.get_chat_member(chat_id=req.channel_username, user_id=user_id)
        if member.status not in ["member", "administrator", "creator"]:
            raise HTTPException(status_code=400, detail="Please join the channel first!")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Could not verify membership. Make sure bot is admin in channel.")

    reward = 0.005
    await users_col.update_one(
        {"_id": user_id},
        {"$inc": {"balance": reward}, "$push": {"joined_channels": req.channel_username}},
    )
    return {"reward": reward}


@app.post("/api/spin")
async def lucky_spin(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])
    user = await users_col.find_one({"_id": user_id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    today = today_str_utc()
    if user.get("last_spin_date") == today:
        raise HTTPException(status_code=400, detail="Daily spin already used! Come back tomorrow.")

    won_prize = round(float(random.choices(SPIN_PRIZES, weights=SPIN_WEIGHTS, k=1)[0]), 2)

    await users_col.update_one(
        {"_id": user_id},
        {
            "$inc": {"balance": won_prize},
            "$set": {"last_spin_date": today, "spins_left": 0},
        },
    )
    await push_notification(user_id, "Lucky Spin", f"You won ${won_prize:.2f} on the daily wheel!")
    return {"prize": won_prize, "spins_left": 0}


@app.post("/api/withdraw")
async def request_withdraw(authorization: str = Header(...), req: WithdrawReq = ...):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])
    user = await users_col.find_one({"_id": user_id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    amount = round(float(req.amount), 4)
    ref_count = int(user.get("ref_count", 0) or 0)
    balance = float(user.get("balance", 0) or 0)

    if amount < MIN_WITHDRAW:
        raise HTTPException(status_code=400, detail=f"Minimum withdrawal is ${MIN_WITHDRAW:.2f}")
    if ref_count < MIN_WITHDRAW_REFS:
        raise HTTPException(
            status_code=400,
            detail=f"At least {MIN_WITHDRAW_REFS} referrals are required to withdraw (you have {ref_count}).",
        )
    if balance < amount:
        raise HTTPException(status_code=400, detail="Insufficient balance")

    await users_col.update_one(
        {"_id": user_id},
        {"$inc": {"balance": -amount, "pending_withdrawal": amount}},
    )

    user_name = user.get("name", "User")
    res = await withdrawals_col.insert_one({
        "user_id": user_id,
        "user_name": user_name,
        "method": req.method,
        "amount": amount,
        "address": req.address.strip(),
        "status": "pending",
        "created_at": datetime.now(timezone.utc),
    })
    wid = str(res.inserted_id)

    await push_notification(
        user_id,
        "Withdrawal Requested",
        f"${amount:.2f} via {req.method} is pending (3–4 days processing).",
    )

    masked = mask_user_display(user_name, user_id)
    masked_body = (
        f"👤 User: <b>{masked}</b>\n"
        f"⏳ Status: <b>PENDING</b>\n"
        f"💳 Method: <b>{req.method}</b>\n"
        f"💵 Amount: <b>${amount:.2f}</b>\n"
        f"🆔 Request ID: <code>{wid}</code>"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Approve & Mark Sent", callback_data=f"wd_approve_{wid}"),
            InlineKeyboardButton("❌ Reject & Refund", callback_data=f"wd_reject_{wid}"),
        ]
    ])

    await send_tg_message(
        ADMIN_ID,
        f"💸 <b>New Withdrawal Request</b>\n\n"
        f"👤 User: {user_name} (<code>{user_id}</code>)\n"
        f"💰 Amount: <b>${amount:.2f}</b>\n"
        f"🏦 Method: {req.method}\n"
        f"📋 Address:\n<code>{req.address.strip()}</code>\n\n"
        f"🆔 Request ID: <code>{wid}</code>",
        reply_markup=keyboard,
    )

    await send_tg_message(
        user_id,
        f"💸 <b>Withdrawal Request Submitted</b>\n\n"
        f"{masked_body}\n\n"
        f"🕒 It may take <b>3–4 days</b> for your withdrawal to be received.",
    )

    await send_tg_message(
        PAYOUT_CHANNEL_ID,
        f"💸 <b>New Withdrawal Request</b>\n\n{masked_body}",
    )

    return {"status": "submitted", "request_id": wid}


@app.post("/api/withdrawals/history")
async def withdrawal_history(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])

    cursor = withdrawals_col.find({"user_id": user_id}).sort("created_at", -1).limit(25)
    items = []
    async for w in cursor:
        created = w.get("created_at")
        items.append({
            "id": str(w["_id"]),
            "method": w.get("method", "Crypto"),
            "amount": float(w.get("amount", 0)),
            "address": w.get("address", ""),
            "status": w.get("status", "pending"),
            "created_at": created.strftime("%Y-%m-%d %H:%M") if created else "",
        })
    return {"withdrawals": items}


# ================= TASKS APIs =================
@app.post("/api/tasks")
async def list_tasks(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])

    claimed_ids = set()
    async for c in task_claims_col.find({"user_id": user_id}, {"task_id": 1}):
        claimed_ids.add(str(c["task_id"]))

    items = []
    async for t in tasks_col.find({"active": {"$ne": False}}).sort("created_at", -1):
        tid = str(t["_id"])
        items.append({
            "id": tid,
            "title": t.get("title", ""),
            "task_type": t.get("task_type", "custom_link"),
            "url": t.get("url", ""),
            "reward": float(t.get("reward", 0)),
            "channel_username": t.get("channel_username"),
            "wait_seconds": int(t.get("wait_seconds", 5)),
            "claimed": tid in claimed_ids,
        })
    return {"tasks": items}


@app.post("/api/tasks/claim")
async def claim_task(authorization: str = Header(...), req: TaskClaimReq = ...):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])

    try:
        oid = ObjectId(req.task_id)
    except InvalidId:
        raise HTTPException(status_code=400, detail="Invalid task ID")

    task = await tasks_col.find_one({"_id": oid, "active": True})
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if await task_claims_col.find_one({"user_id": user_id, "task_id": oid}):
        raise HTTPException(status_code=400, detail="Already claimed this task")

    if task.get("task_type") == "telegram_join":
        ch = task.get("channel_username")
        if not ch:
            raise HTTPException(status_code=400, detail="Channel username missing")
        try:
            member = await bot.get_chat_member(chat_id=ch, user_id=user_id)
            if member.status not in ["member", "administrator", "creator"]:
                raise HTTPException(status_code=400, detail="Please join the Telegram channel first")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=400, detail="Could not verify channel membership")

    reward = float(task.get("reward", 0))
    await task_claims_col.insert_one({
        "user_id": user_id,
        "task_id": oid,
        "claimed_at": datetime.now(timezone.utc),
    })
    await users_col.update_one({"_id": user_id}, {"$inc": {"balance": reward}})
    await push_notification(user_id, "Task Completed", f"Earned +${reward:.2f} from {task.get('title')}")
    return {"reward": reward}

@app.post("/api/milestones")
async def get_milestones(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])
    user = await users_col.find_one({"_id": user_id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    ref_count = int(user.get("ref_count", 0) or 0)
    ads_total = int(user.get("ads_watched_total", 0) or 0)
    claimed = set(user.get("claimed_milestones", []))

    items = []
    for m in MILESTONE_TASKS:
        current = ref_count if m["type"] == "ref" else ads_total
        items.append({
            **m,
            "current": current,
            "completed": current >= m["target"],
            "claimed": m["id"] in claimed,
        })
    return {"milestones": items}


@app.post("/api/milestones/claim")
async def claim_milestone(authorization: str = Header(...), req: MilestoneClaimReq = ...):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])
    user = await users_col.find_one({"_id": user_id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    milestone = next((m for m in MILESTONE_TASKS if m["id"] == req.milestone_id), None)
    if not milestone:
        raise HTTPException(status_code=404, detail="Milestone not found")

    claimed = user.get("claimed_milestones", [])
    if milestone["id"] in claimed:
        raise HTTPException(status_code=400, detail="Already claimed!")

    current = int(user.get("ref_count", 0) or 0) if milestone["type"] == "ref" else int(user.get("ads_watched_total", 0) or 0)
    if current < milestone["target"]:
        raise HTTPException(status_code=400, detail=f"Progress not complete ({current}/{milestone['target']})")

    reward = float(milestone["reward"])
    await users_col.update_one(
        {"_id": user_id},
        {
            "$inc": {"balance": reward},
            "$push": {"claimed_milestones": milestone["id"]},
        },
    )
    await push_notification(user_id, "Milestone Bonus", f"Claimed +${reward:.2f} for {milestone['title']}!")
    return {"reward": reward}

# ================= ADMIN APIs =================
@app.post("/api/admin/stats")
async def admin_stats(authorization: str = Header(...)):
    verify_admin(authorization)

    total_users = await users_col.count_documents({})
    pending_wd = await withdrawals_col.count_documents({"status": "pending"})
    approved_wd = await withdrawals_col.count_documents({"status": "approved"})

    totals_pipeline = [
        {
            "$group": {
                "_id": None,
                "total_balance": {"$sum": {"$ifNull": ["$balance", 0]}},
                "total_watched_ads": {"$sum": {"$ifNull": ["$ads_watched_total", 0]}},
                "total_referrals": {"$sum": {"$ifNull": ["$ref_count", 0]}},
            }
        }
    ]
    agg = await users_col.aggregate(totals_pipeline).to_list(length=1)
    totals = agg[0] if agg else {}

    top_ads_cursor = (
        users_col.find(
            {"ads_watched_total": {"$gt": 0}},
            {"name": 1, "ads_watched_total": 1, "ads_watched_today": 1},
        )
        .sort([("ads_watched_total", -1), ("_id", 1)])
        .limit(10)
    )
    top_ad_watchers = [
        {
            "user_id": u["_id"],
            "name": u.get("name") or "User",
            "ads_total": int(u.get("ads_watched_total", 0) or 0),
            "ads_today": int(u.get("ads_watched_today", 0) or 0),
        }
        async for u in top_ads_cursor
    ]

    top_refs_cursor = (
        users_col.find(
            {"ref_count": {"$gt": 0}},
            {"name": 1, "ref_count": 1, "ref_earned": 1},
        )
        .sort([("ref_count", -1), ("ref_earned", -1), ("_id", 1)])
        .limit(10)
    )
    top_referrers = [
        {
            "user_id": u["_id"],
            "name": u.get("name") or "User",
            "ref_count": int(u.get("ref_count", 0) or 0),
            "ref_earned": float(u.get("ref_earned", 0) or 0),
        }
        async for u in top_refs_cursor
    ]

    return {
        "total_users": total_users,
        "pending_withdrawals": pending_wd,
        "approved_withdrawals": approved_wd,
        "total_user_balance": round(float(totals.get("total_balance", 0) or 0), 3),
        "total_watched_ads": int(totals.get("total_watched_ads", 0) or 0),
        "total_referrals": int(totals.get("total_referrals", 0) or 0),
        "top_ad_watchers": top_ad_watchers,
        "top_referrers": top_referrers,
    }


@app.post("/api/admin/user")
async def admin_user_detail(authorization: str = Header(...), req: AdminUserLookupReq = ...):
    verify_admin(authorization)
    user = await users_col.find_one({"_id": int(req.user_id)})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    recent_wd = []
    async for w in withdrawals_col.find({"user_id": int(req.user_id)}).sort("created_at", -1).limit(10):
        created = w.get("created_at")
        recent_wd.append({
            "id": str(w["_id"]),
            "method": w.get("method", "Crypto"),
            "amount": float(w.get("amount", 0)),
            "status": w.get("status", "pending"),
            "created_at": created.strftime("%Y-%m-%d %H:%M") if created else "",
        })

    return {
        "user": {
            "user_id": user["_id"],
            "name": user.get("name", "User"),
            "balance": round(float(user.get("balance", 0) or 0), 4),
            "ref_count": int(user.get("ref_count", 0) or 0),
            "ref_earned": round(float(user.get("ref_earned", 0) or 0), 4),
            "ads_watched_total": int(user.get("ads_watched_total", 0) or 0),
            "adsgram_watched_today": int(user.get("adsgram_watched_today", 0) or 0),
            "monetag_watched_today": int(user.get("monetag_watched_today", 0) or 0),
            "total_withdrawn": round(float(user.get("total_withdrawn", 0) or 0), 4),
            "pending_withdrawal": round(float(user.get("pending_withdrawal", 0) or 0), 4),
            "streak": int(user.get("streak", 0) or 0),
            "last_spin_date": user.get("last_spin_date") or "-",
        },
        "withdrawals": recent_wd,
    }


@app.post("/api/admin/user/notify")
async def admin_user_notify(authorization: str = Header(...), req: AdminUserNotifyReq = ...):
    verify_admin(authorization)
    text = req.message.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    exists = await users_col.find_one({"_id": int(req.user_id)}, {"_id": 1})
    if not exists:
        raise HTTPException(status_code=404, detail="User not found")

    await push_notification(int(req.user_id), "Admin Notice", text)
    await send_tg_message(int(req.user_id), f"📢 <b>Admin Notice</b>\n\n{text}")
    return {"status": "sent"}


@app.post("/api/admin/withdrawals")
async def admin_withdrawals(authorization: str = Header(...)):
    verify_admin(authorization)
    cursor = withdrawals_col.find({"status": "pending"}).sort("created_at", -1).limit(30)
    rows = []
    async for w in cursor:
        rows.append({
            "id": str(w["_id"]),
            "user_id": w.get("user_id"),
            "user_name": w.get("user_name", "User"),
            "method": w.get("method"),
            "amount": float(w.get("amount", 0)),
            "address": w.get("address"),
            "status": w.get("status"),
        })
    return {"withdrawals": rows}


@app.post("/api/admin/balance")
async def admin_balance(authorization: str = Header(...), req: BalanceAdjustReq = ...):
    verify_admin(authorization)
    res = await users_col.update_one(
        {"_id": int(req.user_id)},
        {"$inc": {"balance": float(req.amount)}},
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="User not found")
    await push_notification(int(req.user_id), "Admin Update", f"{req.reason}: {req.amount:+.3f}")
    return {"status": "updated"}


@app.post("/api/admin/broadcast")
async def admin_broadcast(authorization: str = Header(...), req: BroadcastReq = ...):
    verify_admin(authorization)
    sent, failed = 0, 0
    async for u in users_col.find({}, {"_id": 1}):
        uid = int(u["_id"])
        try:
            await bot.send_message(chat_id=uid, text=req.message)
            await push_notification(uid, "Announcement", req.message)
            sent += 1
        except Exception:
            failed += 1
    return {"sent": sent, "failed": failed}


@app.post("/api/admin/tasks/create")
async def admin_create_task(authorization: str = Header(...), req: TaskCreateReq = ...):
    verify_admin(authorization)
    reward = round(float(req.reward), 4)
    if reward < 0.001 or reward > 0.10:
        raise HTTPException(status_code=400, detail="Reward must be between $0.001 and $0.10")

    doc = {
        "title": req.title.strip(),
        "task_type": req.task_type,
        "url": req.url.strip(),
        "reward": reward,
        "channel_username": req.channel_username.strip() if req.channel_username else None,
        "wait_seconds": max(1, min(int(req.wait_seconds), 60)),
        "active": True,
        "created_at": datetime.now(timezone.utc),
    }
    res = await tasks_col.insert_one(doc)
    return {"id": str(res.inserted_id), "status": "created"}


@app.post("/api/admin/tasks/delete")
async def admin_delete_task(authorization: str = Header(...), req: TaskClaimReq = ...):
    verify_admin(authorization)
    try:
        oid = ObjectId(req.task_id)
    except InvalidId:
        raise HTTPException(status_code=400, detail="Invalid task ID")

    await tasks_col.update_one({"_id": oid}, {"$set": {"active": False}})
    return {"status": "deleted"}


@app.get("/health")
async def health():
    return {"status": "ok", "service": "earnX"}
