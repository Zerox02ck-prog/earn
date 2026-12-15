from motor.motor_asyncio import AsyncIOMotorClient
import os

MONGO_URL = os.getenv(
    "MONGO_URL",
    "mongodb+srv://amarasinghasusantha078_db_user:i84zTXlkNiGzedzr@cluster0.oxoe2hk.mongodb.net/",
)
client = AsyncIOMotorClient(MONGO_URL)
db = client["earnify_db"]

users_col = db["users"]
withdrawals_col = db["withdrawals"]