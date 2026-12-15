import hmac
import hashlib
import json
import random
import asyncio
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes
from datetime import datetime, timezone, timedelta
from urllib.parse import parse_qsl
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from telegram import Bot
from database import users_col, withdrawals_col
app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

BOT_TOKEN = "8871131592:AAH3PZ8o35IuKizw68opowtsZ_KmLjkJ5sQ"
ADMIN_ID = 6257497317  # ඔයාගේ Telegram User ID එක දාන්න
bot = Bot(token=BOT_TOKEN)
MINI_APP_URL = "https://zerox02ck-prog.github.io/earn/"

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

@app.on_event("startup")
async def start_bot_polling():
    tg_app = Application.builder().token(BOT_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start_cmd))
    tg_app.add_handler(CommandHandler("withdrawals", withdrawals_cmd))
    tg_app.add_handler(CommandHandler("approve", approve_cmd))
    tg_app.add_handler(CommandHandler("reject", reject_cmd))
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

    if not user:
        referred_by = None
        if start_param and start_param.isdigit() and int(start_param) != user_id:
            ref_id = int(start_param)
            ref_user = await users_col.find_one({"_id": ref_id})
            if ref_user:
                referred_by = ref_id
                await users_col.update_one(
                    {"_id": ref_id},
                    {"$inc": {"balance": 0.50, "ref_count": 1, "ref_earned": 0.50}}
                )

        user = {
            "_id": user_id,
            "name": first_name,
            "balance": 0.00,
            "streak": 0,
            "last_checkin": None,
            "ads_watched_today": 0,
            "last_ad_date": now.strftime("%Y-%m-%d"),
            "spins_left": 5,
            "last_spin_date": now.strftime("%Y-%m-%d"),
            "joined_channels": [],
            "referred_by": referred_by,
            "ref_count": 0,
            "ref_earned": 0.00,
            "total_withdrawn": 0.00,
            "pending_withdrawal": 0.00
        }
        await users_col.insert_one(user)
    else:
        today_str = now.strftime("%Y-%m-%d")
        updates = {}
        if user.get("last_ad_date") != today_str:
            updates["ads_watched_today"] = 0
            updates["last_ad_date"] = today_str
        if user.get("last_spin_date") != today_str:
            updates["spins_left"] = 5
            updates["last_spin_date"] = today_str
        if updates:
            await users_col.update_one({"_id": user_id}, {"$set": updates})
            user.update(updates)

    return user

@app.post("/api/checkin")
async def daily_checkin(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = tg_user["id"]
    user = await users_col.find_one({"_id": user_id})

    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")

    if user.get("last_checkin") == today_str:
        raise HTTPException(status_code=400, detail="Already claimed today!")

    rewards = [0.30, 0.40, 0.50, 0.80, 1.00, 2.00, 3.00]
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
    return {"reward": reward, "new_streak": new_streak}

@app.post("/api/ad-reward")
async def ad_reward(authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = tg_user["id"]
    user = await users_col.find_one({"_id": user_id})

    if user.get("ads_watched_today", 0) >= 10:
        raise HTTPException(status_code=400, detail="Daily ad limit reached (10/10)")

    reward = 0.20
    await users_col.update_one(
        {"_id": user_id},
        {"$inc": {"balance": reward, "ads_watched_today": 1}}
    )
    return {"reward": reward}

class ChannelVerifyReq(BaseModel):
    channel_username: str

@app.post("/api/verify-channel")
async def verify_channel(req: ChannelVerifyReq, authorization: str = Header(...)):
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

    if user.get("spins_left", 0) <= 0:
        raise HTTPException(status_code=400, detail="No spins left today!")

    # Weighted prizes (වැඩි වාර ගණනක් පොඩි prizes එන විදිහට)
    prizes = [0.1, 0.2, 0.5, 1.0, 2.0, 3.0, 4.0, 5.0]
    weights = [45, 30, 15, 5, 2, 1.5, 1, 0.5]
    won_prize = random.choices(prizes, weights=weights, k=1)[0]

    await users_col.update_one(
        {"_id": user_id},
        {"$inc": {"balance": won_prize, "spins_left": -1}}
    )
    return {"prize": won_prize}

class WithdrawReq(BaseModel):
    method: str
    amount: float
    address: str

@app.post("/api/withdraw")
async def request_withdraw(req: WithdrawReq, authorization: str = Header(...)):
    tg_user = verify_telegram_data(authorization)
    user_id = tg_user["id"]
    user = await users_col.find_one({"_id": user_id})

    if req.amount < 10.0:
        raise HTTPException(status_code=400, detail="Minimum withdrawal is $10.00")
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

    # Admin ට Inline Buttons එක්ක Withdrawal Request එක යවනවා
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

async def handle_withdrawal_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Unauthorized!", show_alert=True)
        return

    await query.answer()
    data = query.data  # wd_approve_<id> හෝ wd_reject_<id>
    action, wid = data.split("_")[1], data.split("_")[2]

    try:
        oid = ObjectId(wid)
    except InvalidId:
        await query.edit_message_text("❌ Invalid Request ID.")
        return

    w = await withdrawals_col.find_one({"_id": oid})
    if not w:
        await query.edit_message_text("❌ Request not found in database.")
        return

    if w.get("status") != "pending":
        await query.edit_message_text(f"⚠️ Already processed ({w.get('status').upper()}).")
        return

    if action == "approve":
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

        # Admin message එක update කරනවා
        await query.edit_message_text(
            text=(
                f"✅ *WITHDRAWAL SENT (APPROVED)*\n\n"
                f"👤 *User:* {w.get('user_name', 'User')} (`{w['user_id']}`)\n"
                f"💰 *Amount:* *${w['amount']:.2f}*\n"
                f"🏦 *Method:* {w['method']}\n"
                f"📋 *Account:* `{w['address']}`"
            ),
            parse_mode="Markdown"
        )

        # User ට Bot එක හරහා "Withdraw Sent" message එක යවනවා
        try:
            await bot.send_message(
                chat_id=w["user_id"],
                text=(
                    f"✅ *Withdraw Sent!*\n\n"
                    f"Your withdrawal of *${w['amount']:.2f}* via *{w['method']}* has been approved and sent to:\n"
                    f"`{w['address']}`\n\n"
                    f"Thank you for using EarnX! 🎉"
                ),
                parse_mode="Markdown"
            )
        except Exception:
            pass

    elif action == "reject":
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

        await query.edit_message_text(
            text=(
                f"❌ *WITHDRAWAL REJECTED & REFUNDED*\n\n"
                f"👤 *User:* {w.get('user_name', 'User')} (`{w['user_id']}`)\n"
                f"💰 *Amount:* *${w['amount']:.2f}*\n"
                f"🏦 *Method:* {w['method']}"
            ),
            parse_mode="Markdown"
        )

        try:
            await bot.send_message(
                chat_id=w["user_id"],
                text=(
                    f"❌ *Withdrawal Rejected*\n\n"
                    f"Your withdrawal request of *${w['amount']:.2f}* ({w['method']}) was rejected, and *${w['amount']:.2f}* has been refunded back to your wallet balance."
                ),
                parse_mode="Markdown"
            )
        except Exception:
            pass
