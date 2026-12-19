import hmac
import hashlib
import json
import random
import asyncio
from typing import Optional
from typing import Literal
from bson import ObjectId
from bson.errors import InvalidId
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, Bot
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes
from datetime import datetime, timezone
from urllib.parse import parse_qsl
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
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

BOT_TOKEN = "8871131592:AAH3PZ8o35IuKizw68opowtsZ_KmLjkJ5sQ"
ADMIN_ID = 6257497317
bot = Bot(token=BOT_TOKEN)
MINI_APP_URL = "https://zerox02ck-prog.github.io/earn/"
SPIN_PRIZES = [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 1.00, 5.00]
SPIN_WEIGHTS = [30, 25, 20, 12, 7, 4, 1.5, 0.5]
AD_COOLDOWN_SECONDS = 20
PROVIDER_DAILY_LIMIT = 10
TaskType = Literal["telegram_join", "facebook_follow", "youtube_subscribe", "custom_link"]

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
    channel_username: Optional[str] = None  # telegram_join සඳහා (උදා: @EarnXInstant)
    wait_seconds: int = 5

class TaskClaimReq(BaseModel):
    task_id: str


def sync_user_spins(user: dict) -> dict:
    """
    User ට ලැබිය යුතු total spins vs භාවිතා කළ spins ගණනය කරලා
    spins_left update කරන helper function එක.
    """
    granted_welcome = 1
    ads_total = int(user.get("ads_watched_total", user.get("ads_watched_today", 0)) or 0)
    refs_total = int(user.get("ref_count", 0) or 0)

    granted_from_ads = ads_total // 5
    granted_from_refs = refs_total // 3

    total_earned_spins = granted_welcome + granted_from_ads + granted_from_refs
    spins_used = int(user.get("spins_used", 0) or 0)
    spins_left = max(0, total_earned_spins - spins_used)

    return {
        "spins_left": spins_left,
        "spins_used": spins_used,
        "total_earned_spins": total_earned_spins,
        "ads_to_next_spin": 5 - (ads_total % 5),
        "refs_to_next_spin": 3 - (refs_total % 3),
    }


async def push_notification(user_id: int, title: str, message: str):
    await notifications_col.insert_one({
        "user_id": int(user_id),
        "title": title,
        "message": message,
        "created_at": datetime.now(timezone.utc),
        "read": False
    })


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
        parse_mode="Markdown"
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
            f"  User: `{w['user_id']}` | *${w['amount']:.2f}* ({w['method']})\n"
            f"  Addr: `{w['address']}`\n"
            f"  `/approve {wid}` | `/reject {wid}`\n"
        )

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def approve_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("භාවිතය: `/approve <withdrawal_id>`", parse_mode="Markdown")
        return

    try:
        oid = ObjectId(context.args[0].strip())
    except InvalidId:
        await update.message.reply_text("❌ Invalid withdrawal ID.")
        return

    w = await withdrawals_col.find_one({"_id": oid})
    if not w or w.get("status") != "pending":
        await update.message.reply_text("❌ Pending request එකක් හමු වුණේ නැහැ.")
        return

    await withdrawals_col.update_one(
        {"_id": oid},
        {"$set": {"status": "approved", "processed_at": datetime.now(timezone.utc)}}
    )
    await users_col.update_one(
        {"_id": w["user_id"]},
        {
            "$inc": {
                "pending_withdrawal": -float(w["amount"]),
                "total_withdrawn": float(w["amount"])
            }
        }
    )

    await update.message.reply_text(f"✅ Approved *${w['amount']:.2f}* for user `{w['user_id']}`.", parse_mode="Markdown")
    try:
        await bot.send_message(
            chat_id=w["user_id"],
            text=f"✅ *Withdrawal Approved!*\nAmount: *${w['amount']:.2f}* ({w['method']}) has been sent.",
            parse_mode="Markdown"
        )
    except Exception:
        pass


async def reject_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("භාවිතය: `/reject <withdrawal_id>`", parse_mode="Markdown")
        return

    try:
        oid = ObjectId(context.args[0].strip())
    except InvalidId:
        await update.message.reply_text("❌ Invalid withdrawal ID.")
        return

    w = await withdrawals_col.find_one({"_id": oid})
    if not w or w.get("status") != "pending":
        await update.message.reply_text("❌ Pending request එකක් හමු වුණේ නැහැ.")
        return

    await withdrawals_col.update_one(
        {"_id": oid},
        {"$set": {"status": "rejected", "processed_at": datetime.now(timezone.utc)}}
    )
    await users_col.update_one(
        {"_id": w["user_id"]},
        {
            "$inc": {
                "pending_withdrawal": -float(w["amount"]),
                "balance": float(w["amount"])
            }
        }
    )

    await update.message.reply_text(f"↩️ Rejected & refunded *${w['amount']:.2f}* to user `{w['user_id']}`.", parse_mode="Markdown")
    try:
        await bot.send_message(
            chat_id=w["user_id"],
            text=f"⚠️ *Withdrawal Rejected*\nAmount: *${w['amount']:.2f}* has been refunded back to your balance.",
            parse_mode="Markdown"
        )
    except Exception:
        pass


async def handle_withdrawal_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return

    await query.answer()

    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized!", show_alert=True)
        return

    try:
        data = query.data or ""
        parts = data.split("_", 2)
        if len(parts) != 3:
            return

        action = parts[1]
        wd_id = parts[2]

        wd = await withdrawals_col.find_one({"_id": ObjectId(wd_id)})
        if not wd:
            await query.edit_message_text(
                query.message.text + "\n\n⚠️ Withdrawal record not found."
            )
            return

        if wd.get("status") != "pending":
            await query.edit_message_text(
                query.message.text + f"\n\nℹ️ Already marked as: {wd.get('status')}"
            )
            return

        user_id = int(wd["user_id"])
        amount = float(wd["amount"])
        method = wd.get("method", "Crypto")
        address = wd.get("address", "")

        if action == "approve":
            await withdrawals_col.update_one(
                {"_id": wd["_id"]},
                {"$set": {"status": "approved", "updated_at": datetime.now(timezone.utc)}}
            )
            await users_col.update_one(
                {"_id": user_id},
                {
                    "$inc": {
                        "total_withdrawn": amount,
                        "pending_withdrawal": -amount
                    }
                }
            )
            await query.edit_message_text(
                query.message.text + "\n\n✅ **APPROVED & MARKED SENT**",
                parse_mode="Markdown"
            )
            await push_notification(user_id, "Withdrawal Approved", f"${amount:.2f} via {method} has been sent.")
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=(
                        f"✅ *Withdrawal Approved!*\n\n"
                        f"💵 Amount: *${amount:.2f}*\n"
                        f"🏦 Method: *{method}*\n"
                        f"📬 Address: `{address}`\n\n"
                        f"Your payment has been sent."
                    ),
                    parse_mode="Markdown"
                )
            except Exception as notify_err:
                print("User notify error:", notify_err)

        elif action == "reject":
            await withdrawals_col.update_one(
                {"_id": wd["_id"]},
                {"$set": {"status": "rejected", "updated_at": datetime.now(timezone.utc)}}
            )
            await users_col.update_one(
                {"_id": user_id},
                {
                    "$inc": {
                        "balance": amount,
                        "pending_withdrawal": -amount
                    }
                }
            )
            await query.edit_message_text(
                query.message.text + "\n\n❌ **REJECTED & REFUNDED**",
                parse_mode="Markdown"
            )
            await push_notification(user_id, "Withdrawal Rejected", f"${amount:.2f} has been refunded to your balance.")
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=(
                        f"❌ *Withdrawal Rejected*\n\n"
                        f"💵 Amount: *${amount:.2f}* has been refunded to your balance."
                    ),
                    parse_mode="Markdown"
                )
            except Exception as notify_err:
                print("User notify error:", notify_err)

    except Exception as e:
        print("Callback error:", e)
        try:
            await query.answer(f"Error: {str(e)[:150]}", show_alert=True)
        except Exception:
            pass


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


@app.post("/api/init")
async def init_user(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = tg_user["id"]
    first_name = tg_user.get("first_name", "User")
    start_param = tg_user.get("start_param")

    user = await users_col.find_one({"_id": user_id})
    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")

    if not user:
        referred_by = None
        if start_param and start_param.isdigit() and int(start_param) != user_id:
            ref_id = int(start_param)
            ref_user = await users_col.find_one({"_id": ref_id})
            if ref_user:
                referred_by = ref_id
                await users_col.update_one(
                    {"_id": ref_id},
                    {"$inc": {"balance": 0.05, "ref_count": 1, "ref_earned": 0.05}}
                )
                await push_notification(
                    ref_id,
                    "New Referral",
                    f"{first_name} joined using your link! +$0.05"
                )

        user = {
            "_id": user_id,
            "name": first_name,
            "balance": 0.00,
            "streak": 0,
            "last_checkin": None,
            "ads_watched_today": 0,
            "adsgram_watched_today": 0,
            "monetag_watched_today": 0,
            "ads_watched_total": 0,
            "last_ad_date": today_str,
            "spins_used": 0,
            "spins_left": 1,
            "joined_channels": [],
            "referred_by": referred_by,
            "ref_count": 0,
            "ref_earned": 0.00,
            "total_withdrawn": 0.00,
            "pending_withdrawal": 0.00
        }
        await users_col.insert_one(user)
    else:
        updates = {}
        if user.get("last_ad_date") != today_str:
            updates["ads_watched_today"] = 0
            updates["adsgram_watched_today"] = 0
            updates["monetag_watched_today"] = 0
            updates["last_ad_date"] = today_str
        else:
            if "adsgram_watched_today" not in user:
                updates["adsgram_watched_today"] = 0
            if "monetag_watched_today" not in user:
                updates["monetag_watched_today"] = 0
        if "ads_watched_total" not in user:
            updates["ads_watched_total"] = int(user.get("ads_watched_today", 0) or 0)
        if "spins_used" not in user:
            updates["spins_used"] = 0

        merged_user = {**user, **updates}
        spin_state = sync_user_spins(merged_user)
        updates["spins_left"] = spin_state["spins_left"]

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
        time_str = created.strftime("%H:%M") if created else ""
        items.append({
            "id": str(doc["_id"]),
            "title": doc.get("title", "Update"),
            "message": doc.get("message", ""),
            "time": time_str,
            "unread": not bool(doc.get("read", False))
        })

    await notifications_col.update_many(
        {"user_id": user_id, "read": False},
        {"$set": {"read": True}}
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
    user_id = tg_user["id"]
    user = await users_col.find_one({"_id": user_id})

    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")

    if user.get("last_checkin") == today_str:
        raise HTTPException(status_code=400, detail="Already claimed today!")

    rewards = [0.01, 0.03, 0.05, 0.08, 0.10, 0.20, 0.30]
    current_streak = user.get("streak", 0)
    reward = rewards[current_streak % 7]
    new_streak = (current_streak % 7) + 1

    await users_col.update_one(
        {"_id": user_id},
        {
            "$inc": {"balance": reward},
            "$set": {"streak": new_streak, "last_checkin": today_str}
        }
    )
    await push_notification(user_id, "Daily Check-in", f"Claimed +${reward:.2f} streak bonus!")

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
    today_str = now.strftime("%Y-%m-%d")

    is_new_day = user.get("last_ad_date") != today_str
    provider_today = 0 if is_new_day else int(user.get(provider_field, 0) or 0)

    if provider_today >= PROVIDER_DAILY_LIMIT:
        raise HTTPException(
            status_code=400,
            detail=f"{provider_label} daily limit reached ({PROVIDER_DAILY_LIMIT}/{PROVIDER_DAILY_LIMIT})"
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
                detail=f"Please wait {remaining}s before claiming another ad reward."
            )

    reward = 0.01
    if is_new_day:
        await users_col.update_one(
            {"_id": user_id},
            {
                "$inc": {"balance": reward, "ads_watched_total": 1},
                "$set": {
                    "last_ad_date": today_str,
                    "last_ad_reward_at": now,
                    "ads_watched_today": 1,
                    "adsgram_watched_today": 1 if provider == "adsgram" else 0,
                    "monetag_watched_today": 1 if provider == "monetag" else 0,
                }
            }
        )
    else:
        await users_col.update_one(
            {"_id": user_id},
            {
                "$inc": {
                    "balance": reward,
                    "ads_watched_today": 1,
                    "ads_watched_total": 1,
                    provider_field: 1
                },
                "$set": {
                    "last_ad_date": today_str,
                    "last_ad_reward_at": now
                }
            }
        )

    updated_user = await users_col.find_one({"_id": user_id})
    spin_state = sync_user_spins(updated_user)
    await users_col.update_one(
        {"_id": user_id},
        {"$set": {"spins_left": spin_state["spins_left"]}}
    )

    await push_notification(
        user_id,
        "Ad Reward",
        f"Earned +${reward:.2f} from {provider_label} ad."
    )

    return {
        "reward": reward,
        "provider": provider,
        "adsgram_watched_today": updated_user.get("adsgram_watched_today", 0),
        "monetag_watched_today": updated_user.get("monetag_watched_today", 0),
        "ads_watched_today": updated_user.get("ads_watched_today", 0),
        "spins_left": spin_state["spins_left"]
    }


@app.post("/api/verify-channel")
async def verify_channel(authorization: str = Header(...), req: ChannelVerifyReq = ...):
    tg_user = verify_telegram_data(authorization)
    user_id = tg_user["id"]
    user = await users_col.find_one({"_id": user_id})

    if req.channel_username in user.get("joined_channels", []):
        raise HTTPException(status_code=400, detail="Already claimed this channel!")

    try:
        member = await bot.get_chat_member(chat_id=req.channel_username, user_id=user_id)
        if member.status not in ["member", "administrator", "creator"]:
            raise HTTPException(status_code=400, detail="Please join the channel first!")
    except Exception:
        raise HTTPException(status_code=400, detail="Could not verify membership. Make sure bot is admin in channel.")

    reward = 0.10
    await users_col.update_one(
        {"_id": user_id},
        {
            "$inc": {"balance": reward},
            "$push": {"joined_channels": req.channel_username}
        }
    )
    return {"reward": reward}


@app.post("/api/spin")
async def lucky_spin(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = tg_user["id"]
    user = await users_col.find_one({"_id": user_id})

    spin_state = sync_user_spins(user)
    if spin_state["spins_left"] <= 0:
        raise HTTPException(
            status_code=400,
            detail="No spins left! Watch 5 ads or invite 3 friends to get +1 spin."
        )

    won_prize = round(float(random.choices(SPIN_PRIZES, weights=SPIN_WEIGHTS, k=1)[0]), 2)

    await users_col.update_one(
        {"_id": user_id},
        {"$inc": {"balance": won_prize, "spins_used": 1}}
    )

    updated_user = await users_col.find_one({"_id": user_id})
    new_spin_state = sync_user_spins(updated_user)
    await users_col.update_one(
        {"_id": user_id},
        {"$set": {"spins_left": new_spin_state["spins_left"]}}
    )
    await push_notification(user_id, "Lucky Spin", f"You won ${won_prize:.2f} on the wheel!")

    return {"prize": won_prize, "spins_left": new_spin_state["spins_left"]}


@app.post("/api/withdraw")
async def request_withdraw(authorization: str = Header(...), req: WithdrawReq = ...):
    tg_user = verify_telegram_data(authorization)
    user_id = tg_user["id"]
    user = await users_col.find_one({"_id": user_id})

    if req.amount < 2.0:
        raise HTTPException(status_code=400, detail="Minimum withdrawal is $2.00")
    if user.get("balance", 0) < req.amount:
        raise HTTPException(status_code=400, detail="Insufficient balance")

    await users_col.update_one(
        {"_id": user_id},
        {"$inc": {"balance": -req.amount, "pending_withdrawal": req.amount}}
    )

    res = await withdrawals_col.insert_one({
        "user_id": user_id,
        "user_name": user.get("name", "User"),
        "method": req.method,
        "amount": req.amount,
        "address": req.address,
        "status": "pending",
        "created_at": datetime.now(timezone.utc)
    })
    wid = str(res.inserted_id)
    await push_notification(user_id, "Withdrawal Requested", f"${req.amount:.2f} via {req.method} is pending.")

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Approve & Mark Sent", callback_data=f"wd_approve_{wid}"),
            InlineKeyboardButton("❌ Reject & Refund", callback_data=f"wd_reject_{wid}")
        ]
    ])

    try:
        await bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                f"💸 *New Withdrawal Request*\n\n"
                f"👤 *User:* {user.get('name', 'User')} (`{user_id}`)\n"
                f"💰 *Amount:* *${req.amount:.2f}*\n"
                f"🏦 *Method:* {req.method}\n"
                f"📋 *Account / Address:*\n`{req.address}`\n\n"
                f"🆔 *Request ID:* `{wid}`"
            ),
            reply_markup=keyboard,
            parse_mode="Markdown"
        )
    except Exception as e:
        print("Admin notify error:", e)

    return {"status": "submitted"}

def verify_admin(authorization: str):
    tg_user = verify_telegram_data(authorization)
    if int(tg_user["id"]) != ADMIN_ID:
        raise HTTPException(status_code=403, detail="Admin access required")
    return tg_user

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
            {"name": 1, "ads_watched_total": 1, "ads_watched_today": 1}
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
            {"name": 1, "ref_count": 1, "ref_earned": 1}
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
        "total_user_balance": round(float(totals.get("total_balance", 0) or 0), 2),
        "total_watched_ads": int(totals.get("total_watched_ads", 0) or 0),
        "total_referrals": int(totals.get("total_referrals", 0) or 0),
        "top_ad_watchers": top_ad_watchers,
        "top_referrers": top_referrers,
    }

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
        {"$inc": {"balance": float(req.amount)}}
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="User not found")
    await push_notification(int(req.user_id), "Admin Update", f"{req.reason}: {req.amount:+.2f}")
    return {"status": "updated"}

@app.post("/api/admin/broadcast")
async def admin_broadcast(authorization: str = Header(...), req: BroadcastReq = ...):
    verify_admin(authorization)
    sent = 0
    failed = 0
    async for u in users_col.find({}, {"_id": 1}):
        uid = int(u["_id"])
        try:
            await bot.send_message(chat_id=uid, text=req.message)
            await push_notification(uid, "Announcement", req.message)
            sent += 1
        except Exception:
            failed += 1
    return {"sent": sent, "failed": failed}

@app.post("/api/tasks")
async def list_tasks(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])

    claimed_ids = set()
    async for c in task_claims_col.find({"user_id": user_id}, {"task_id": 1}):
        claimed_ids.add(str(c["task_id"]))

    items = []
    async for t in tasks_col.find({"active": True}).sort("created_at", -1):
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

@app.post("/api/admin/tasks/create")
async def admin_create_task(authorization: str = Header(...), req: TaskCreateReq = ...):
    verify_admin(authorization)
    if req.reward <= 0:
        raise HTTPException(status_code=400, detail="Reward must be greater than 0")

    doc = {
        "title": req.title.strip(),
        "task_type": req.task_type,
        "url": req.url.strip(),
        "reward": float(req.reward),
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

    already = await task_claims_col.find_one({"user_id": user_id, "task_id": oid})
    if already:
        raise HTTPException(status_code=400, detail="Already claimed this task")

    task_type = task.get("task_type")
    if task_type == "telegram_join":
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

@app.post("/api/withdrawals/history")
async def withdrawal_history(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = int(tg_user["id"])

    cursor = withdrawals_col.find({"user_id": user_id}).sort("created_at", -1).limit(25)
    items = []
    async for w in cursor:
        created = w.get("created_at")
        date_str = created.strftime("%Y-%m-%d %H:%M") if created else ""
        items.append({
            "id": str(w["_id"]),
            "method": w.get("method", "Crypto"),
            "amount": float(w.get("amount", 0)),
            "address": w.get("address", ""),
            "status": w.get("status", "pending"),
            "created_at": date_str,
        })
    return {"withdrawals": items}
    
@app.get("/health")
async def health():
    return {"status": "ok", "service": "earnX"}
