import uuid

# ------------------------------------------------------------------------------
# Runtime state: ожидающие выбора торренты
# ------------------------------------------------------------------------------

# Ключ — (chat_id, user_id).
# Состояние существует только в памяти и сбрасывается при перезапуске.
_pending_torrents = {}


# ------------------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------------------

def t(lang, section, key, **kwargs):
    # Доступ к языковым сообщениям.

    text = lang.get(section, {}).get(key, key)
    return text.format(**kwargs)


# ------------------------------------------------------------------------------
# Jellyfin: показать список медиатек
# ------------------------------------------------------------------------------

def _request_libraries(ctx, chat_id, user_id, user_name, torrent_data):
    # Получает актуальные медиатеки и показывает inline-кнопки.

    send = ctx["send"]
    jellyfin = ctx["jellyfin"]

    try:
        libraries = jellyfin()
    except Exception as e:
        send(chat_id, "❌ Не удалось получить список медиатек Jellyfin.")
        return

    if not libraries:
        send(chat_id, "В Jellyfin нет доступных медиатек.")
        return

    # Создаём уникальный идентификатор текущего запроса.
    request_id = uuid.uuid4().hex[:8]

    keyboard = []
    available_libraries = {}

    for library in libraries:
        item_id = library.get("item_id")
        name = library.get("name")

        if not item_id or not name:
            continue

        item_id = str(item_id)
        available_libraries[item_id] = library

        keyboard.append([{
            "text": name,
            "callback_data": f"jf:{request_id}:{item_id}"
        }])

    if not keyboard:
        send(chat_id, "Не удалось сформировать список медиатек.")
        return

    # Ключ временного состояния: чат и пользователь.
    key = (chat_id, user_id)

    # Сохраняем торрент и идентификатор запроса до выбора пользователя.
    _pending_torrents[key] = {
        "request_id": request_id,
        "user_name": user_name,
        "torrent_data": torrent_data,
        "libraries": available_libraries
    }

    # Показываем кнопки выбора.
    result = send(
        chat_id,
        "Выберите медиатеку:",
        reply_markup={
            "inline_keyboard": keyboard
        }
    )

    # Если сообщение не отправилось — удаляем временное состояние.
    if not result:
        _pending_torrents.pop(key, None)


# ------------------------------------------------------------------------------
# Обработчик текстовых сообщений и magnet
# ------------------------------------------------------------------------------

def handle_text(ctx, msg, user_name):
    # Обрабатывает команды и magnet-ссылки.

    send = ctx["send"]
    lang = ctx["lang"]

    chat_id = msg["chat"]["id"]
    user_id = msg["from"]["id"]
    text = msg.get("text", "").strip()

    # /start и /help
    if text in ("/start", "/help"):
        send(chat_id, t(lang, "start", "text"))
        return True

    # Проверка magnet
    if not text.startswith("magnet:?xt=urn:btih:"):
        return False

    # Вместо немедленной передачи в Transmission
    # сначала предлагаем выбрать медиатеку.
    _request_libraries(
        ctx,
        chat_id,
        user_id,
        user_name,
        {
            "type": "magnet",
            "magnet": text
        }
    )

    return True


# ------------------------------------------------------------------------------
# Обработчик .torrent файлов
# ------------------------------------------------------------------------------

def handle_document(ctx, msg, user_name):
    # Скачивает .torrent и ожидает выбора медиатеки.

    send = ctx["send"]
    lang = ctx["lang"]
    download_file = ctx["download_file"]

    chat_id = msg["chat"]["id"]
    user_id = msg["from"]["id"]

    doc = msg["document"]
    filename = doc.get("file_name", "")

    # Проверка расширения.
    if not filename.lower().endswith(".torrent"):
        send(chat_id, t(lang, "errors", "invalid_file", user=user_name))

        ctx["emit"]("event", {
            "reason": "invalid_input",
            "type": "file",
            "name": filename,
            "user_name": user_name
        })

        return

    # Скачивание файла из Telegram.
    try:
        file_data = download_file(doc["file_id"])
    except Exception:
        send(chat_id, t(lang, "errors", "download_failed", user=user_name))
        return

    # Сохраняем bytes в памяти до выбора медиатеки.
    _request_libraries(
        ctx,
        chat_id,
        user_id,
        user_name,
        {
            "type": "torrent",
            "torrent_bytes": file_data,
            "filename": filename
        }
    )


# ------------------------------------------------------------------------------
# Callback Query: пользователь выбрал медиатеку
# ------------------------------------------------------------------------------

def handle_callback(ctx, callback):
    # Обрабатывает нажатие inline-кнопки выбора медиатеки.

    send = ctx["send"]
    transmission = ctx["transmission"]
    emit = ctx["emit"]
    answer = ctx["answer_callback"]
    lang = ctx["lang"]

    callback_id = callback["id"]
    user_id = callback["from"]["id"]

    message = callback.get("message", {})
    chat_id = message.get("chat", {}).get("id")
    data = callback.get("data", "")

    if not chat_id or not data.startswith("jf:"):
        answer(callback_id)
        return

    key = (chat_id, user_id)
    pending = _pending_torrents.get(key)

    # Проверяем, что у пользователя есть ожидающий торрент.
    if not pending:
        answer(
            callback_id,
            "Запрос устарел. Отправьте торрент ещё раз."
        )
        return

    # Разбираем callback_data: jf:request_id:item_id
    parts = data.split(":", 2)

    if len(parts) != 3:
        answer(callback_id, "Некорректная кнопка.")
        return

    _, request_id, item_id = parts

    # Проверяем, что кнопка относится к последнему ожидающему торренту.
    if request_id != pending["request_id"]:
        answer(
            callback_id,
            "Эта кнопка устарела. Выберите медиатеку в последнем сообщении."
        )
        return

    # Проверяем, что ItemId есть в списке показанных медиатек.
    library = pending["libraries"].get(item_id)

    if not library:
        answer(callback_id, "Неизвестная медиатека.")
        return

    answer(callback_id, f"Выбрано: {library['name']}")

    torrent_data = pending["torrent_data"]
    torrent_type = torrent_data["type"]

    # --------------------------------------------------------------------------
    # Передача торрента в Transmission
    # --------------------------------------------------------------------------

    # Формируем метку на основе ItemId выбранной медиатеки Jellyfin.
    label = f"jf_{item_id}"

    if torrent_type == "magnet":
        result = transmission(
            magnet=torrent_data["magnet"],
            label=label
        )
        section = "magnet"

    else:
        result = transmission(
            torrent_bytes=torrent_data["torrent_bytes"],
            label=label
        )
        section = "torrent"

    # --------------------------------------------------------------------------
    # Ответ пользователю
    # --------------------------------------------------------------------------

    status_map = {
        "success": "added",
        "duplicate": "duplicate",
        "error": "error"
    }

    status_key = status_map.get(result, "error")

    send(
        chat_id,
        t(lang, section, status_key, user=pending["user_name"])
    )

    # --------------------------------------------------------------------------
    # Событие Home Assistant
    # --------------------------------------------------------------------------

    event = {
        "reason": f"{torrent_type}_{result}",
        "user_name": pending["user_name"],
        "library_id": item_id
    }

    if torrent_type == "torrent":
        event["name"] = torrent_data["filename"]

    emit("event", event)
