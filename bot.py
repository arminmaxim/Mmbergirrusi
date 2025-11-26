from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes
from telegram.error import BadRequest
import datetime
import json
import urllib.parse
import logging
import os

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

DB_FILE = 'users_db.json'
users_db = {}
posts_db = {}

ADMIN_IDS = [8289136797, 8421172073]  # ID администратора, замените на свой ID

def is_admin(user_id):
    return user_id in ADMIN_IDS

def load_db():
    global users_db, posts_db
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                users_db = data.get('users', {})
                posts_db = data.get('posts', {})
        except Exception as e:
            logger.exception("Не удалось загрузить БД, запускаем с чистого листа: %s", e)
            users_db = {}
            posts_db = {}
    else:
        users_db = {}
        posts_db = {}

def save_db():
    global users_db, posts_db
    try:
        with open(DB_FILE, 'w', encoding='utf-8') as f:
            json.dump({'users': users_db, 'posts': posts_db}, f, indent=4, ensure_ascii=False)
    except Exception:
        logger.exception("Не удалось сохранить БД")

load_db()

MANDATORY_CHANNELS = ['@siberia_tech', '@su_member']
MOTHER_CHANNEL = '@su_member'
BOT_TOKEN = '8496325943:AAHL6SJTzNq9Q8v328N64gDYoM247Rr1Q-E'

CHANNELS = ['@channel1', '@channel2', '@channel3', '@channel4', '@channel5']
ORDERS = {
    '10_members': {'members': 10, 'cost': 20},
    '20_members': {'members': 20, 'cost': 40},
    '50_members': {'members': 50, 'cost': 110},
    '100_members': {'members': 100, 'cost': 200},
}
DIAMOND_PER_CHANNEL = 10
DAILY_DIAMOND = 5
REFERRAL_DIAMOND = 3
RECEIVE_DIAMOND_AMOUNT = 1

def get_user(user_id):
    key = str(user_id)
    if key not in users_db:
        users_db[key] = {
            'diamonds': 0,
            'referrals': 0,
            'orders': [],
            'join_date': datetime.datetime.now().strftime('%Y-%m-%d'),
            'last_daily': None,
            'transfers_in': 0,
            'transfers_out': 0,
            'referrer': None,
            'pending_order': None,
            'pending_transfer': None,
            'verified': False,
            'claimed_posts': [],
            'unsubs_fined': [],
        }
    if 'claimed_posts' not in users_db[key]:
        users_db[key]['claimed_posts'] = []
    if 'orders' not in users_db[key]:
        users_db[key]['orders'] = []
    if 'unsubs_fined' not in users_db[key]:
        users_db[key]['unsubs_fined'] = []
    return users_db[key]

async def check_membership(context: ContextTypes.DEFAULT_TYPE, user_id: int, channel):
    try:
        member = await context.bot.get_chat_member(chat_id=channel, user_id=user_id)
        return member.status in ['member', 'administrator', 'creator']
    except BadRequest:
        return False
    except Exception:
        logger.exception("Ошибка проверки подписки")
        return False

async def is_verified(context, user_id):
    for channel in MANDATORY_CHANNELS:
        if not await check_membership(context, user_id, channel):
            return False
    return True

### --- 1. Проверка отписок и штрафы ---
async def check_unsub_penalties(context: ContextTypes.DEFAULT_TYPE):
    for user_id_str, user in users_db.items():
        user_id = int(user_id_str)
        for post_key in user.get('claimed_posts', []):
            if post_key in user.get('unsubs_fined', []):
                continue  # Уже оштрафован ранее
            post = posts_db.get(post_key)
            if not post:
                continue
            channel = '@' + post['channel']
            in_channel = await check_membership(context, user_id, channel)
            created_at = post.get('created_at', '2020-01-01 00:00:00')
            try:
                date_got = datetime.datetime.strptime(created_at, '%Y-%m-%d %H:%M:%S')
            except:
                continue
            if (not in_channel and (datetime.datetime.now() - date_got).days < 4):
                # Штрафуем и возвращаем заказчику
                if user['diamonds'] >= RECEIVE_DIAMOND_AMOUNT * 2:
                    user['diamonds'] -= RECEIVE_DIAMOND_AMOUNT * 2
                    owner = get_user(int(post['owner_id']))
                    owner['diamonds'] += RECEIVE_DIAMOND_AMOUNT * 2
                    user['unsubs_fined'].append(post_key)
                    save_db()
                    try:
                        await context.bot.send_message(
                            chat_id=user_id,
                            text="❗️Вы покинули канал, за который получили алмаз. С вас списано 2 алмаза по правилам!"
                        )
                    except Exception:
                        pass

### --- 2. Админ-панель ---
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_admin(user_id):
        await update.message.reply_text("Нет доступа!")
        return
    total_users = len(users_db)
    total_orders = len(posts_db)
    completed_orders = sum(1 for post in posts_db.values() if post.get('completed'))
    total_diamonds = sum(user.get('diamonds', 0) for user in users_db.values())
    top_users = sorted(users_db.items(), key=lambda u: u[1]['diamonds'], reverse=True)[:5]
    top_str = '\n'.join([f"{users_db[uid]['diamonds']} — {users_db[uid].get('username', uid)}" for uid, _ in top_users])
    text = (f"👑 Админ-панель\n"
            f"Всего пользователей: {total_users}\n"
            f"Всего заказов: {total_orders}, из них выполнено: {completed_orders}\n"
            f"Общий баланс алмазов: {total_diamonds}\n"
            f"\n🥇 Топ-5 по алмазам:\n"
            f"{top_str if top_str else 'Нет'}\n"
            "\nКоманды:\n"
            "/ban <user_id> — бан; /add_diamond <id> <n> — выдать алмазы")
    await update.message.reply_text(text)

### --- 8. Прогресс по заказам (бар и проценты) ---
def get_order_status_text(order, post_entry):
    completed = post_entry.get('current_members', 0) if post_entry else 0
    total = order['target']
    percent = int(100 * completed / total) if total > 0 else 0
    status = order['status']
    bar = '▓' * (percent // 10) + '░' * (10 - percent // 10)
    return (f"📦 {order['order_key']}: {status}\n"
            f"Выполнено: {completed}/{total} ({percent}%)\n"
            f"Прогресс: [{bar}]")

### --- 9. Рефералы (прямые и 2-уровня) и топ ----
def get_referral_text(user_id):
    referred = [uid for uid, u in users_db.items() if u.get('referrer') == str(user_id)]
    tree_count = 0
    for first in referred:
        r2 = [uid for uid, u in users_db.items() if u.get('referrer') == str(first)]
        tree_count += len(r2)
    txt = (f"Ваша пригласительная ссылка: https://t.me/Test00zbot?start={user_id}\n"
           f"Прямых рефералов: {len(referred)}\n"
           f"Рефералы 2-го уровня: {tree_count}\n")
    # Топ-5 по рефералам
    ratings = sorted(users_db.items(), key=lambda u: u[1].get('referrals', 0), reverse=True)[:5]
    leaders = '\n'.join([f"{users_db[uid]['referrals']} — {users_db[uid].get('username', uid)}" for uid, _ in ratings])
    txt += f"\n🥇 ТОП-5 по приглашённым:\n{leaders or 'Нет'}"
    return txt

### --- Основные команды и хендлеры ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user = get_user(user_id)
    if context.args and len(context.args) > 0:
        try:
            referrer_id = int(context.args[0])
            if referrer_id != user_id:
                user['referrer'] = str(referrer_id)
        except ValueError:
            pass
    is_member = await is_verified(context, user_id)
    user['verified'] = is_member
    if is_member:
        if user.get('referrer'):
            ref = get_user(int(user['referrer']))
            ref['diamonds'] += REFERRAL_DIAMOND
            ref['referrals'] += 1
            save_db()
        keyboard = [
            [InlineKeyboardButton("Получить ежедневные алмазы", callback_data='daily_diamond')],
            [InlineKeyboardButton("Профиль", callback_data='profile')],
            [InlineKeyboardButton("Заказать участников", callback_data='order_member')],
            [InlineKeyboardButton("Перевести алмазы", callback_data='transfer_diamond')],
            [InlineKeyboardButton("Реферальная ссылка", callback_data='referral')],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.message.reply_text('Ваша подписка подтверждена! Используйте меню ниже.', reply_markup=reply_markup)
        save_db()
    else:
        channels_list = "\n".join([f"{i+1}. {ch}" for i, ch in enumerate(MANDATORY_CHANNELS)])
        await update.message.reply_text(
            f'Пожалуйста, сначала подпишитесь на обязательные каналы:\n{channels_list}\n'
            'После этого выполните команду /start.'
        )

async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user = get_user(user_id)
    text = update.message.text.strip() if update.message and update.message.text else ''
    is_member = await is_verified(context, user_id)
    if not is_member:
        channels_list = "\n".join([f"{i+1}. {ch}" for i, ch in enumerate(MANDATORY_CHANNELS)])
        await update.message.reply_text(
            f'Пожалуйста, сначала подпишитесь на обязательные каналы:\n{channels_list}\n'
            'После этого выполните команду /start.'
        )
        return
    if user['pending_order']:
        channel_id = text
        if channel_id.startswith('@'):
            order_key = user['pending_order']
            cost = ORDERS[order_key]['cost']
            members_target = ORDERS[order_key]['members']
            if user['diamonds'] < cost:
                await update.message.reply_text('Недостаточно алмазов.')
                return
            user['diamonds'] -= cost
            user['pending_order'] = None
            try:
                channel_username = channel_id.lstrip('@')
                text_post = (
                    f"📢 Канал @{channel_username} разместил заказ на участников! Подпишитесь и получите алмазы.\n\n"
                    f"💎 За подписку вы получите {RECEIVE_DIAMOND_AMOUNT} алмаз и поможете развитию канала!"
                )
                encoded_channel = urllib.parse.quote_plus(channel_username)
                keyboard_post = [
                    [InlineKeyboardButton("Подписаться на канал", url=f'https://t.me/{channel_username}')],
                    [InlineKeyboardButton("Получить алмазы", callback_data=f'receive_diamond:{user_id}:{encoded_channel}')],
                ]
                reply_markup_post = InlineKeyboardMarkup(keyboard_post)
                sent = await context.bot.send_message(chat_id=MOTHER_CHANNEL, text=text_post, reply_markup=reply_markup_post)
                post_chat_id = sent.chat.id
                post_message_id = sent.message_id
                post_key = f"{post_chat_id}:{post_message_id}"
                posts_db[post_key] = {
                    'owner_id': str(user_id),
                    'channel': channel_username,
                    'order_key': order_key,
                    'target_members': members_target,
                    'current_members': 0,
                    'claimed_users': [],
                    'chat_id': post_chat_id,
                    'message_id': post_message_id,
                    'created_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    'completed': False,
                }
                user['orders'].append({'order_key': order_key, 'post_key': post_key, 'status': 'active', 'target': members_target})
                save_db()
                await update.message.reply_text('Ваш заказ зарегистрирован, пост опубликован в главном канале.')
            except Exception as e:
                logger.exception("Не удалось опубликовать заказ в главном канале: %s", e)
                await update.message.reply_text('Ошибка при публикации. Добавьте бота в администраторы вашего канала!')
        else:
            await update.message.reply_text('Пожалуйста, отправьте айди канала в формате @channel.')
    elif user['pending_transfer']:
        try:
            parts = text.split()
            if len(parts) == 2:
                target_id = int(parts[0])
                amount = int(parts[1])
                target = get_user(target_id)
                if amount > 0 and user['diamonds'] >= amount:
                    user['diamonds'] -= amount
                    user['transfers_out'] += amount
                    target['diamonds'] += amount
                    target['transfers_in'] += amount
                    user['pending_transfer'] = None
                    save_db()
                    await update.message.reply_text(f'Перевод {amount} алмазов пользователю {target_id} выполнен.')
                else:
                    await update.message.reply_text('Неверный ID пользователя или недостаточно алмазов.')
            else:
                await update.message.reply_text('Формат: user_id количество_алмазов (например: 123456789 10)')
        except ValueError:
            await update.message.reply_text('Формат: user_id количество_алмазов (например: 123456789 10)')

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    user_id = query.from_user.id
    user = get_user(user_id)
    data = query.data
    is_member = await is_verified(context, user_id)

    if data.startswith('receive_diamond:'):
        try:
            _, owner_str, encoded_channel = data.split(':', 2)
            owner_id = int(owner_str)
            channel = urllib.parse.unquote_plus(encoded_channel)
            post_chat_id = query.message.chat.id
            post_message_id = query.message.message_id
            post_key = f"{post_chat_id}:{post_message_id}"
            if not is_member or str(user_id) not in users_db:
                await query.answer("⚠️ Сначала перейдите в бота и подпишитесь на все обязательные каналы", show_alert=False)
                return
            if post_key in user.get('claimed_posts', []):
                await query.answer("❌ Вы уже получили награду за этот заказ", show_alert=False)
                return
            is_channel_member = await check_membership(context, user_id, f'@{channel}')
            if not is_channel_member:
                await query.answer("⚠️ Подпишитесь на канал заказчика, чтобы получить алмаз", show_alert=False)
                return
            if user_id == owner_id:
                await query.answer("❌ Вы не можете получить алмаз с собственного заказа", show_alert=False)
                return
            user['diamonds'] += RECEIVE_DIAMOND_AMOUNT
            user['claimed_posts'].append(post_key)
            post_entry = posts_db.get(post_key)
            if post_entry:
                if str(user_id) not in post_entry.get('claimed_users', []):
                    post_entry['claimed_users'].append(str(user_id))
                    post_entry['current_members'] = len(post_entry['claimed_users'])
                if not post_entry.get('completed', False) and post_entry['current_members'] >= post_entry['target_members']:
                    post_entry['completed'] = True
                    owner = get_user(int(post_entry['owner_id']))
                    for o in owner.get('orders', []):
                        if o.get('post_key') == post_key and o.get('status') == 'active':
                            o['status'] = 'completed'
                            break
                    try:
                        await context.bot.delete_message(chat_id=post_entry['chat_id'], message_id=post_entry['message_id'])
                    except Exception:
                        pass
                    try:
                        await context.bot.send_message(chat_id=int(post_entry['owner_id']),
                                                      text=f"✅ Ваш заказ ({post_entry['order_key']}) выполнен и пост удалён.")
                    except Exception:
                        pass
            save_db()
            await query.answer(f"🎉 Вы подписались на @{channel} и получили {RECEIVE_DIAMOND_AMOUNT} алмаз.", show_alert=False)
        except Exception as e:
            logger.exception("receive_diamond Ошибка: %s", e)
            await query.answer("❌ Ошибка при получении алмаза!", show_alert=False)
        return

    if not is_member:
        channels_list = "\n".join([f"{i+1}. {ch}" for i, ch in enumerate(MANDATORY_CHANNELS)])
        await query.answer("Сначала подпишитесь на все обязательные каналы", show_alert=False)
        try:
            await query.edit_message_text(
                f'Пожалуйста, сначала подпишитесь на обязательные каналы:\n{channels_list}\n'
                'После этого выполните команду /start.'
            )
        except Exception:
            pass
        return

    if data == 'daily_diamond':
        text = (
            "📌 Тут можно собирать алмазы разными способами, затем тратить их на заказ участников для вашего канала.\n\n"
            "1️⃣ Подпишитесь на указанные каналы и нажмите кнопку для получения алмазов.\n"
            "2️⃣ Привлекайте новых людей по вашей реферальной ссылке — получите бонус.\n"
            "⚠️ Если вы выйдете из канала в течение 4 дней, алмазы будут списаны и возвращены заказчику!"
        )
        keyboard = [
            [InlineKeyboardButton("Подписаться на канал заказчика", url=f'https://t.me/{MOTHER_CHANNEL[1:]}')],
            [InlineKeyboardButton("Получить алмазы за подписки", callback_data='get_channel_diamonds')],
            [InlineKeyboardButton("Получить ежедневный алмаз", callback_data='get_daily')],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        try:
            await query.edit_message_text(text, reply_markup=reply_markup)
        except Exception:
            pass
        return

    if data == 'get_daily':
        today = datetime.date.today()
        last_daily = user['last_daily']
        if isinstance(last_daily, str):
            try:
                last_daily = datetime.datetime.strptime(last_daily, '%Y-%m-%d').date()
            except Exception:
                last_daily = None
        if last_daily is None or last_daily < today:
            user['diamonds'] += DAILY_DIAMOND
            user['last_daily'] = today.strftime('%Y-%m-%d')
            save_db()
            await query.answer(f'✅ {DAILY_DIAMOND} ежедневных алмазов начислены', show_alert=False)
        else:
            await query.answer('Сегодня вы уже получили ежедневные алмазы.', show_alert=False)

    elif data == 'get_channel_diamonds':
        diamonds_added = 0
        for channel in CHANNELS:
            if await check_membership(context, user_id, channel):
                diamonds_added += DIAMOND_PER_CHANNEL
        if diamonds_added > 0:
            user['diamonds'] += diamonds_added
            save_db()
            await query.answer(f'✅ {diamonds_added} алмазов за подписки начислены!', show_alert=False)
        else:
            await query.answer('Подписка на каналы для награды не подтверждена.', show_alert=False)

    elif data == 'profile':
        username = query.from_user.username or "Не указано"
        first_name = query.from_user.first_name or "Не указано"
        orders_text = ""
        for o in user.get('orders', []):
            post = posts_db.get(o.get('post_key', ''))
            orders_text += get_order_status_text(o, post) + '\n'
        if not orders_text:
            orders_text = "Нет зарегистрированных заказов."
        text = (
            f"🗣 Имя: {first_name}\n"
            f"🆔 Юзернейм: @{username}\n"
            f"🔰 ID пользователя: {user_id}\n"
            f"📉 Алмазы: {user['diamonds']}\n"
            f"📆 Дата регистрации: {user['join_date']}\n\n"
            "💳 Переводы\n"
            f"📥 Получено: {user['transfers_in']}\n"
            f"📤 Отправлено: {user['transfers_out']}\n\n"
            "👥 Рефералы\n"
            f"{get_referral_text(user_id)}\n"
            f"📦 Заказы:\n{orders_text}"
        )
        try:
            await query.edit_message_text(text)
        except Exception:
            pass

    elif data == 'referral':
        link = f'https://t.me/su_memberbot?start={user_id}'
        try:
            await query.edit_message_text(f'Ваша реферальная ссылка:\n{link}')
        except Exception:
            pass

    elif data == 'order_member':
        keyboard = [
            [InlineKeyboardButton(f"{ORDERS['10_members']['members']} участников | {ORDERS['10_members']['cost']} алмазов", callback_data='order_10_members')],
            [InlineKeyboardButton(f"{ORDERS['20_members']['members']} участников | {ORDERS['20_members']['cost']} алмазов", callback_data='order_20_members')],
            [InlineKeyboardButton(f"{ORDERS['50_members']['members']} участников | {ORDERS['50_members']['cost']} алмазов", callback_data='order_50_members')],
            [InlineKeyboardButton(f"{ORDERS['100_members']['members']} участников | {ORDERS['100_members']['cost']} алмазов", callback_data='order_100_members')],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        try:
            await query.edit_message_text('Выберите необходимый пакет:', reply_markup=reply_markup)
        except Exception:
            pass

    elif data.startswith('order_'):
        order_key = data.replace('order_', '')
        if order_key in ORDERS:
            cost = ORDERS[order_key]['cost']
            if user['diamonds'] >= cost:
                user['pending_order'] = order_key
                save_db()
                text = (
                    "✅ Чтобы получить участников, добавьте бота в администраторы своего канала, а затем отправьте айди канала\n"
                    "👉 Пример: @durov"
                )
                try:
                    await query.edit_message_text(text)
                except Exception:
                    pass
            else:
                try:
                    await query.edit_message_text('Недостаточно алмазов.')
                except Exception:
                    pass

    elif data == 'transfer_diamond':
        user['pending_transfer'] = True
        save_db()
        try:
            await query.edit_message_text('Для перевода алмазов отправьте ID пользователя и количество (пример: 123456789 10)')
        except Exception:
            pass

    else:
        await query.answer()

async def daily_diamond_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    is_member = await is_verified(context, user_id)
    if not is_member:
        channels_list = "\n".join([f"{i+1}. {ch}" for i, ch in enumerate(MANDATORY_CHANNELS)])
        await update.message.reply_text(
            f'Пожалуйста, сначала подпишитесь на обязательные каналы:\n{channels_list}\n'
            'После этого выполните команду /start.'
        )
        return
    text = (
        "📌 Тут можно собирать алмазы разными способами, затем тратить их на заказ участников для вашего канала.\n\n"
        "1️⃣ Подпишитесь на указанные каналы и нажмите кнопку для получения алмазов.\n"
        "2️⃣ Привлекайте новых людей по вашей реферальной ссылке — получите бонус.\n"
        "⚠️ Если вы выйдете из канала в течение 4 дней, алмазы будут списаны и возвращены заказчику!"
    )
    keyboard = [
        [InlineKeyboardButton("Подписаться на канал заказчика", url=f'https://t.me/{MOTHER_CHANNEL[1:]}')],
        [InlineKeyboardButton("Получить алмазы за подписки", callback_data='get_channel_diamonds')],
        [InlineKeyboardButton("Получить ежедневный алмаз", callback_data='get_daily')],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(text, reply_markup=reply_markup)

# profile_command уже реализовано выше с поддержкой статистики

async def order_member_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    is_member = await is_verified(context, user_id)
    if not is_member:
        channels_list = "\n".join([f"{i+1}. {ch}" for i, ch in enumerate(MANDATORY_CHANNELS)])
        await update.message.reply_text(
            f'Пожалуйста, сначала подпишитесь на обязательные каналы:\n{channels_list}\n'
            'После этого выполните команду /start.'
        )
        return
    keyboard = [
        [InlineKeyboardButton(f"{ORDERS['10_members']['members']} участников | {ORDERS['10_members']['cost']} алмазов", callback_data='order_10_members')],
        [InlineKeyboardButton(f"{ORDERS['20_members']['members']} участников | {ORDERS['20_members']['cost']} алмазов", callback_data='order_20_members')],
        [InlineKeyboardButton(f"{ORDERS['50_members']['members']} участников | {ORDERS['50_members']['cost']} алмазов", callback_data='order_50_members')],
        [InlineKeyboardButton(f"{ORDERS['100_members']['members']} участников | {ORDERS['100_members']['cost']} алмазов", callback_data='order_100_members')],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text('Выберите необходимый пакет:', reply_markup=reply_markup)

async def transfer_diamond_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    is_member = await is_verified(context, user_id)
    user = get_user(user_id)
    if not is_member:
        channels_list = "\n".join([f"{i+1}. {ch}" for i, ch in enumerate(MANDATORY_CHANNELS)])
        await update.message.reply_text(
            f'Пожалуйста, сначала подпишитесь на обязательные каналы:\n{channels_list}\n'
            'После этого выполните команду /start.'
        )
        return
    user['pending_transfer'] = True
    save_db()
    await update.message.reply_text('Для перевода алмазов отправьте ID пользователя и количество (пример: 123456789 10)')

async def referral_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    is_member = await is_verified(context, user_id)
    if not is_member:
        channels_list = "\n".join([f"{i+1}. {ch}" for i, ch in enumerate(MANDATORY_CHANNELS)])
        await update.message.reply_text(
            f'Пожалуйста, сначала подпишитесь на обязательные каналы:\n{channels_list}\n'
            'После этого выполните команду /start.'
        )
        return
    link = f'https://t.me/su_memberbot?start={user_id}'
    await update.message.reply_text(f'Ваша реферальная ссылка:\n{link}')

def main():
    application = ApplicationBuilder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler('start', start))
    application.add_handler(CommandHandler('daily_diamond', daily_diamond_command))
    application.add_handler(CommandHandler('profile', profile_command))
    application.add_handler(CommandHandler('order_member', order_member_command))
    application.add_handler(CommandHandler('transfer_diamond', transfer_diamond_command))
    application.add_handler(CommandHandler('referral', referral_command))
    application.add_handler(CommandHandler('admin', admin_panel))
    application.add_handler(CallbackQueryHandler(button_handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, message_handler))
    # Периодическая проверка штрафов за отписки (каждые 10 минут)
    job_queue = application.job_queue
    job_queue.run_repeating(check_unsub_penalties, interval=600, first=10)
    logger.info("Бот запускается...")
    application.run_polling()

if __name__ == '__main__':
    main()