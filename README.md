# AI-Memory

Портфолио-кейс. Долгие проекты теряют решения между сессиями, а новые записи могут противоречить старым. AI-Memory хранит проверяемый контекст в локальной Markdown-вики и возвращает его по привязке рабочего проекта.

**Поток.** Итог разговора → выбор владельца → локальная заметка или очередь → согласованный Gemini preview → отдельное подтверждение записи → Markdown и Git.

- Локальная запись остаётся в отдельной папке. Для Gemini разрешение относится к одному файлу и его SHA-256. Preview создаёт черновик, apply требует отдельного разрешения на запись.
- Исправление выбирает конкретный ID и версию. Предложение показывает обе формулировки и причину. Старая версия сохраняется в истории и исключается из активной сводки.
- Поиск использует лексическое совпадение по словам в контексте привязанного проекта. Он ограничивает число и размер результатов. Семантического поиска и автоматического разрешения противоречий нет.

## Установка и проверка

Нужны Python 3.10+ и Git. Публичный репозиторий содержит код и пустые шаблоны. Сделайте отдельную локальную копию, уберите из неё remote до ввода своих данных. Храните публичный исходник отдельно. Укажите абсолютный путь к своей копии в `AI_MEMORY_VAULT` и привязывайте только внешние рабочие проекты. Скрипты используют базу рядом с собой. Не направляйте публичную копию на существующую личную базу через ссылки или настройки hooks.

Из корня отдельной базы проверьте сценарии без сети:

```sh
python3 -B scripts/test_dot_capture.py
python3 -B scripts/test_dot_gemini.py
python3 -B scripts/test_project_context.py
```

Тесты создают временные базы и проверяют сохранение, очередь, независимые согласия, замену решения, ответы SessionStart и локальный поиск. Запуск реальных сессий приложений этими тестами не проверяется. Для Gemini требуется отдельно настроенный Antigravity CLI. Проверка секретов ограничена. Просматривайте отправляемый текст и содержимое Git перед публикацией.

[Сохранение заметок](Память_Dot.md) · [Очередь и согласия](Dot_и_Gemini.md) · [Контекст и поиск](Память_проектов.md) · [Безопасность](SECURITY.md)

**English summary.** A local Markdown memory workflow with separate consent for model submission and wiki writes, explicit decision versioning, and bounded lexical retrieval scoped to a registered project. Offline tests use isolated synthetic vaults.

## Происхождение и лицензия / Provenance and license

Основа проекта — [AI-Memory-Starter-Pack от Андрея explAIn](https://t.me/andrey_explain/23), вдохновлённый [LLM Wiki Андрея Карпати](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f). AI-Memory расширяет исходный комплект интеграцией Dot–Gemini, согласованным захватом заметок и поиском по контексту проекта.

[MIT](LICENSES/MIT.txt) применяется **только** к следующим шести файлам в части прав, принадлежащих Александру Придаче (Spalexy):

- `scripts/dot_capture.py`
- `scripts/dot_gemini.py`
- `scripts/project_context.py`
- `scripts/test_dot_capture.py`
- `scripts/test_dot_gemini.py`
- `scripts/test_project_context.py`

Остальные файлы, включая материалы исходного комплекта и внесённые в них изменения, не лицензируются этим уведомлением. Лицензия исходного комплекта и разрешение на распространение производной версии пока не подтверждены. Это уведомление не предоставляет прав на сторонние материалы или зависимости и не заменяет разрешение их правообладателей.

**English:** The project builds on the [AI-Memory-Starter-Pack](https://t.me/andrey_explain/23), inspired by [Andrej Karpathy’s LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f). The MIT license applies only to the six explicitly listed files above, to the extent of rights held by Aleksandr Pridacha (Spalexy). It is not a repository-wide license. All other files and third-party material are excluded; the underlying starter pack's redistribution permissions remain unverified.
