"""
舞萌DX投币功能 — 基于 BotClient 直接实现

命令列表（在群中回复）：
  v[数字] / z[数字]   生成收款二维码（有效期5分钟）
  退款                确认退款
  余额                查询余额
  投[数字] / t[数字]   投币（需先发送机台图片）
  账单                查看最近账单（管理员）
  充值 <QQ> <金额>     为用户充值（管理员）

图片检测：发送机台图片后自动提示投币
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import qrcode
import requests
from PIL import Image

from ncatbot.app import BotClient
from ncatbot.core import registrar, from_event
from ncatbot.utils import get_config_manager

bot = BotClient()

# ==================== 常量 ====================
COIN_PER_GAME = 1
QRCODE_EXPIRE_TIME = 300
COIN_REQUEST_EXPIRE_TIME = 60
DATA_FILE = Path("maimai_coin_data.json")

# ==================== 运行时状态 ====================
_pending_qrcodes: Dict[str, dict] = {}
_pending_coin: Dict[str, dict] = {}
_data_lock = asyncio.Lock()

# ==================== 数据持久化 ====================


def _load_data() -> dict:
    if DATA_FILE.exists():
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    data.setdefault("balances", {})
                    data.setdefault("bills", [])
                    return data
        except Exception:
            pass
    return {"balances": {}, "bills": []}


def _save_data(data: dict) -> None:
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"保存数据失败: {e}")


data = _load_data()


def get_balance(user_id: str) -> int:
    return data["balances"].get(user_id, 0)


def add_balance(user_id: str, amount: int) -> None:
    data["balances"][user_id] = get_balance(user_id) + amount
    _save_data(data)


def deduct_balance(user_id: str, amount: int) -> bool:
    bal = get_balance(user_id)
    if bal >= amount:
        data["balances"][user_id] = bal - amount
        _save_data(data)
        return True
    return False


def add_bill(
    user_id: str,
    user_name: str,
    type_: str,
    amount: int,
    before: int,
    after: int,
    note: str = "",
) -> None:
    data["bills"].append(
        {
            "id": len(data["bills"]) + 1,
            "user_id": user_id,
            "user_name": user_name,
            "type": type_,
            "amount": amount,
            "balance_before": before,
            "balance_after": after,
            "note": note,
            "created_at": datetime.now().isoformat(),
        }
    )
    _save_data(data)


# ==================== 工具函数 ====================


def _is_admin(user_id: str) -> bool:
    mgr = get_config_manager()
    return str(user_id) == str(mgr.root)


def _generate_qrcode(amount: int, user_id: str) -> str:
    qr_data = f"maimai|{user_id}|{amount}|{int(time.time())}"
    img = qrcode.make(qr_data)
    qr_dir = Path("qrcodes")
    qr_dir.mkdir(exist_ok=True)
    qr_path = qr_dir / f"{user_id}_{int(time.time())}.png"
    img.save(qr_path)
    return str(qr_path)


async def _wait_session_reply(event, timeout: float = 30.0) -> Optional[str]:
    """等待同 session 的文本回复，超时返回 None。"""
    pred = from_event(event)
    try:
        reply = await bot.dispatcher.wait_event(pred, timeout=timeout)
        return getattr(reply.data, "raw_message", "").strip()
    except asyncio.TimeoutError:
        return None


async def _detect_machine(image_source: str) -> bool:
    """检测图片是否为机台（简单启发式）。"""
    try:
        if image_source.startswith("http"):
            resp = requests.get(image_source, timeout=10)
            img = Image.open(resp.content)
        else:
            img = Image.open(image_source)

        w, h = img.size
        if w < 200 or h < 200:
            return False

        gray = img.convert("L")
        pixels = list(gray.getdata())
        avg = sum(pixels) / len(pixels)
        if avg < 50 or avg > 200:
            return False
        return True
    except Exception:
        return False


async def _download_image(image_source: str, user_id: str) -> Optional[str]:
    try:
        if image_source.startswith("http"):
            resp = requests.get(image_source, timeout=10)
            img_dir = Path("images")
            img_dir.mkdir(exist_ok=True)
            img_path = img_dir / f"{user_id}_{int(time.time())}.png"
            with open(img_path, "wb") as f:
                f.write(resp.content)
            return str(img_path)
        elif os.path.exists(image_source):
            return image_source
    except Exception:
        pass
    return None


def _perform_coin(image_path: str, games: int) -> bool:
    """执行投币操作（当前为模拟）。替换为真实投币逻辑。"""
    print(f"[投币] {games} 局，图片: {image_path}")
    return True


# ==================== 定时清理任务 ====================


async def _cleanup_qrcodes():
    while True:
        await asyncio.sleep(60)
        now = time.time()
        for key in list(_pending_qrcodes.keys()):
            if now - _pending_qrcodes[key]["created_at"] > QRCODE_EXPIRE_TIME:
                path = _pending_qrcodes[key].get("qr_path", "")
                if path and os.path.exists(path):
                    os.remove(path)
                del _pending_qrcodes[key]


async def _cleanup_coin_requests():
    while True:
        await asyncio.sleep(30)
        now = time.time()
        for key in list(_pending_coin.keys()):
            if now - _pending_coin[key]["created_at"] > COIN_REQUEST_EXPIRE_TIME:
                del _pending_coin[key]


# ==================== 命令处理器 ====================


@registrar.on_command("余额")
async def cmd_balance(event):
    """查询余额"""
    user_id = getattr(event.data, "user_id", "")
    bal = get_balance(user_id)
    await event.reply(f"您当前余额为 {bal} 币", at_sender=True)


@registrar.on_command("退款")
async def cmd_refund(event):
    """退款确认"""
    user_id = getattr(event.data, "user_id", "")
    bal = get_balance(user_id)
    if bal <= 0:
        await event.reply("您当前余额为0，无需退款")
        return

    await event.reply(
        f"确认退款？当前余额 {bal} 币。回复 y 确认，其他内容取消。",
        at_sender=True,
    )

    reply = await _wait_session_reply(event, timeout=30)
    if reply is None:
        await event.reply("退款超时，已取消", at_sender=True)
        return

    if reply.lower() == "y":
        user_name = getattr(event.data.sender, "nickname", "")
        add_bill(user_id, user_name, "refund", bal, bal, 0, "退款")
        data["balances"][user_id] = 0
        _save_data(data)
        await event.reply(f"退款成功！已退还 {bal} 币", at_sender=True)
    else:
        await event.reply("退款已取消", at_sender=True)


@registrar.on_command("账单")
async def cmd_bills(event):
    """查看账单（管理员）"""
    user_id = getattr(event.data, "user_id", "")
    if not _is_admin(user_id):
        await event.reply("无权执行此操作", at_sender=True)
        return

    bills = data.get("bills", [])
    if not bills:
        await event.reply("暂无账单记录")
        return

    lines = ["账单记录:"]
    for bill in reversed(bills[-20:]):
        bt = bill["created_at"].split("T")[0]
        bt_type = {"coin": "投币", "recharge": "充值", "refund": "退款"}.get(
            bill["type"], bill["type"]
        )
        lines.append(
            f"  [{bt}] {bill['user_name']}({bill['user_id']}) "
            f"{bt_type} {bill['amount']}币 "
            f"(余额: {bill['balance_before']}→{bill['balance_after']})"
        )
    await event.reply("\n".join(lines))


# ==================== 群消息处理器（模式匹配 + 图片检测） ====================


@registrar.on_event("message.group")
async def on_group_message(event):
    """处理群消息：v[数字] / z[数字] / 投[数字] / 充值 / 图片检测"""
    raw = getattr(event.data, "raw_message", "").strip()
    user_id = getattr(event.data, "user_id", "")
    user_name = getattr(event.data.sender, "nickname", "")

    # ---- v[数字] / z[数字]：收款二维码 ----
    m = re.match(r"^[vz](\d+)$", raw)
    if m:
        amount = int(m.group(1))
        if amount > 0:
            qr_path = _generate_qrcode(amount, user_id)
            key = f"qr_{user_id}_{int(time.time())}"
            _pending_qrcodes[key] = {
                "user_id": user_id,
                "amount": amount,
                "qr_path": qr_path,
                "created_at": time.time(),
            }
            await event.reply(
                f"收款二维码已生成（{amount}币），有效期5分钟。请付款后联系管理员确认到账。",
                image=qr_path,
                at_sender=True,
            )
        return

    # ---- 充值 <QQ> <金额>（管理员） ----
    m = re.match(r"^充值\s+(\d+)\s+(\d+)$", raw)
    if m:
        if not _is_admin(user_id):
            await event.reply("无权执行此操作", at_sender=True)
            return
        target_id = m.group(1)
        amount = int(m.group(2))
        if amount <= 0:
            await event.reply("金额必须大于0")
            return
        before = get_balance(target_id)
        add_balance(target_id, amount)
        after = get_balance(target_id)
        add_bill(target_id, "管理员充值", "recharge", amount, before, after, "管理员充值")
        await event.reply(
            f"已为用户 {target_id} 充值 {amount} 币，当前余额 {after} 币"
        )
        return

    # ---- 投[数字] / t[数字]：投币 ----
    m = re.match(r"^[投t](\d+)$", raw)
    if m:
        games = int(m.group(1))
        if games <= 0:
            await event.reply("局数必须大于0")
            return

        key = f"coin_{user_id}"
        if key not in _pending_coin:
            await event.reply("未找到待处理的投币请求，请先发送机台图片")
            return

        coin_info = _pending_coin[key]
        if time.time() - coin_info["created_at"] > COIN_REQUEST_EXPIRE_TIME:
            del _pending_coin[key]
            await event.reply("投币请求已过期，请重新发送机台图片")
            return

        total = games * COIN_PER_GAME
        bal = get_balance(user_id)
        if bal < total:
            await event.reply(
                f"余额不足！当前余额 {bal} 币，需要 {total} 币（{games}局 × {COIN_PER_GAME}币/局）"
            )
            return

        before = bal
        success = _perform_coin(coin_info["image_path"], games)
        if success:
            deduct_balance(user_id, total)
            after = get_balance(user_id)
            add_bill(user_id, user_name, "coin", total, before, after, f"投币 {games} 局")
            await event.reply(
                f"投币成功！扣除 {total} 币，剩余余额 {after} 币"
            )
        else:
            await event.reply("投币失败，请联系管理员")
        del _pending_coin[key]
        return

    # ---- 图片检测 ----
    msg = getattr(event.data, "message", None)
    if msg and hasattr(msg, "filter_image"):
        images = msg.filter_image()
        if images:
            await _handle_image(event, images)


async def _handle_image(event, images: List):
    """处理机台图片"""
    user_id = getattr(event.data, "user_id", "")
    first = images[0]
    src = getattr(first, "url", "") or getattr(first, "file", "")
    if not src:
        return

    if not await _detect_machine(src):
        return

    img_path = await _download_image(src, user_id)
    if not img_path:
        await event.reply("图片下载失败")
        return

    key = f"coin_{user_id}"
    _pending_coin[key] = {
        "user_id": user_id,
        "image_path": img_path,
        "created_at": time.time(),
    }
    await event.reply(
        "检测到机台图片！请在1分钟内回复投几局，格式：投[数字]/t[数字]",
        at_sender=True,
    )


# ==================== 启动 ====================


@bot.on_startup()
async def on_start():
    asyncio.create_task(_cleanup_qrcodes())
    asyncio.create_task(_cleanup_coin_requests())
    print("舞萌DX投币功能已启动")


if __name__ == "__main__":
    bot.run()