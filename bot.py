import os
import asyncio
import logging
import pandas as pd
import gspread
from datetime import datetime
from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile
from aiogram.filters import Command

# ==========================================
# 1. НАСТРОЙКИ
# ==========================================
BOT_TOKEN = "8126745820:AAGB7E_FK9utFRA2tw7qjYD4Hb0C_wStlpo"
GOOGLE_SHEET_ID = "1crbEcwYOyBj-xeicJtt6DyjneeHe5t4mol9d4jfF-l4"
CREDS_FILE = "/app/creds.json"

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Глобальные переменные
user_data_frames = {}
global_stock = {}  # {артикул: количество_доступно}
selected_point = {} # Храним выбранную точку для каждого пользователя

# ==========================================
# 2. КЛАВИАТУРЫ
# ==========================================
def get_main_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📦 1. Загрузить остатки 1С", callback_data="load_1c")],
        [InlineKeyboardButton(text="🏬 2. Выбрать КоронаСити", callback_data="pt_КоронаСити")],
        [InlineKeyboardButton(text="🏬 2. Выбрать КоронаЗамок", callback_data="pt_КоронаЗамок")]
    ])

restart_kb = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="🔄 В начало", callback_data="start_over")]
])

# ==========================================
# 3. ОБРАБОТКА СООБЩЕНИЙ И ФАЙЛОВ
# ==========================================

@dp.message(Command("start"))
@dp.callback_query(F.data == "start_over")
async def cmd_start(event):
    msg = event if isinstance(event, Message) else event.message
    user_id = event.from_user.id
    user_data_frames[user_id] = []
    
    text = (
        "👋 **Система расчета заказов активна!**\n\n"
        "Порядок действий:\n"
        "1️⃣ Нажмите кнопку загрузки остатков и пришлите файл из 1С.\n"
        "2️⃣ Выберите торговую точку.\n"
        "3️⃣ Пришлите файлы с остатками из магазинов."
    )
    
    if isinstance(event, CallbackQuery):
        await msg.edit_text(text, reply_markup=get_main_menu(), parse_mode="Markdown")
    else:
        await msg.answer(text, reply_markup=get_main_menu(), parse_mode="Markdown")

@dp.callback_query(F.data == "load_1c")
async def ask_1c_file(callback: CallbackQuery):
    await callback.message.edit_text("📥 Жду файл из 1С (CSV).\nБот автоматически найдет колонку 'Доступно'.")

@dp.callback_query(F.data.startswith("pt_"))
async def point_selected(callback: CallbackQuery):
    point = callback.data.replace("pt_", "")
    selected_point[callback.from_user.id] = point
    await callback.message.edit_text(
        f"📍 Выбрана точка: **{point}**\n\nПрисылайте Excel/CSV файлы с остатками магазинов.",
        parse_mode="Markdown"
    )

@dp.message(F.document)
async def handle_docs(message: Message):
    user_id = message.from_user.id
    file_name = message.document.file_name.lower()
    
    os.makedirs("/app/downloads", exist_ok=True)
    file_path = f"/app/downloads/{message.document.file_name}"
    await bot.download(message.document, destination=file_path)

    # Определяем тип файла по названию
    if any(word in file_name for word in ["остатки", "сплат", "1с"]):
        # Это файл из 1С с общими остатками склада
        try:
            global global_stock
            df_1c = pd.read_csv(file_path, skiprows=4)
            # Берем Артикул (0) и Доступно (11)
            df_1c = df_1c.iloc[:, [0, 11]]
            df_1c.columns = ['art', 'avail']
            df_1c['art'] = df_1c['art'].astype(str).str.strip()
            
            global_stock = pd.Series(df_1c.avail.values, index=df_1c.art).to_dict()
            await message.answer(f"✅ База склада обновлена! Товарных позиций: {len(global_stock)}")
        except Exception as e:
            await message.answer(f"❌ Ошибка в файле 1С: {e}")
    else:
        # Это файл остатков конкретного магазина
        try:
            df = pd.read_excel(file_path) if file_name.endswith(('.xlsx', '.xls')) else pd.read_csv(file_path)
            if user_id not in user_data_frames: user_data_frames[user_id] = []
            user_data_frames[user_id].append(df)
            
            count = len(user_data_frames[user_id])
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"📊 Считать заказ ({count} ф.)", callback_data="calculate")]
            ])
            await message.answer(f"📎 Файл магазина принят ({count} шт.).", reply_markup=kb)
        except Exception as e:
            await message.answer(f"❌ Не удалось прочитать файл магазина: {e}")

# ==========================================
# 4. РАСЧЕТ И ВЫДАЧА РЕЗУЛЬТАТА
# ==========================================

@dp.callback_query(F.data == "calculate")
async def run_calculation(callback: CallbackQuery):
    user_id = callback.from_user.id
    point = selected_point.get(user_id, "КоронаСити") # По умолчанию
    
    status_msg = await callback.message.edit_text("⏳ Идет сверка с Google Таблицей и остатками 1С...")
    
    try:
        # 1. Тянем данные из Google Sheets
        gc = gspread.service_account(filename=CREDS_FILE)
        sh = gc.open_by_key(GOOGLE_SHEET_ID)
        worksheet = sh.get_worksheet(0) 
        base_df = pd.DataFrame(worksheet.get_all_records())
        
        # 2. Собираем данные из присланных файлов магазина
        shop_data = pd.concat(user_data_frames[user_id])
        shop_data.columns = [c.strip() for c in shop_data.columns]
        
        # 3. Соединяем План (Google) и Факт (Магазин)
        res = pd.merge(base_df, shop_data[['Артикул', 'Остаток']], on='Артикул', how='left').fillna(0)
        
        # 4. Считаем чистую потребность
        res['Нужно'] = res[point] - res['Остаток']
        res = res[res['Нужно'] > 0].copy()

        # 5. Проверяем наличие на складе 1С
        final_rows = []
        for _, row in res.iterrows():
            art = str(row['Артикул']).strip()
            needed = row['Нужно']
            stock_1c = global_stock.get(art, 0)
            
            try: stock_1c = float(stock_1c)
            except: stock_1c = 0
            
            if stock_1c >= needed:
                status, to_ship = "✅ Ок", needed
            elif stock_1c > 0:
                status, to_ship = f"⚠️ Частично (Склад: {int(stock_1c)})", stock_1c
            else:
                status, to_ship = "❌ Нет на складе", 0
            
            final_rows.append({
                'Артикул': art,
                'Штрихкод': row.get('Штрихкод', ''),
                'Наименование': row.get('Наименование', ''),
                'План': row[point],
                'В магазине': row['Остаток'],
                'Требуется': needed,
                'Доступно в 1С': stock_1c,
                'ИТОГО К ОТГРУЗКЕ': to_ship,
                'СТАТУС': status
            })

        output_df = pd.DataFrame(final_rows)
        file_path = f"/app/downloads/Order_{point}_{datetime.now().strftime('%d_%m')}.xlsx"
        output_df.to_excel(file_path, index=False)
        
        await bot.send_document(user_id, FSInputFile(file_path), caption=f"📊 Заказ для {point}\nС учетом фактических остатков склада.")
        await status_msg.edit_text("✅ Расчет завершен успешно!", reply_markup=restart_kb)
        
    except Exception as e:
        await status_msg.edit_text(f"❌ Ошибка расчета: {e}", reply_markup=restart_kb)
    finally:
        user_data_frames[user_id] = []

# ==========================================
# 5. ЗАПУСК
# ==========================================
async def main():
    logging.basicConfig(level=logging.INFO)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
