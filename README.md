# mc-uuid-migrator

CLI-утилита на Python для миграции UUID игрока по папке сервера или мира Minecraft (включая тяжёлые модпаки вроде ATM 10 / NeoForge). Заменяет старый UUID на новый в бинарных NBT-файлах (в строках и `IntArray[4]`), в `block_entities` и `Entities` внутри регионов Anvil (`.mca`), в текстовых конфигах и в именах файлов.

## Возможности

- **NBT (`.dat`, `.dat_old`, `.nbt`):** рекурсивный поиск и замена строковых UUID, ключей словарей и массивов `IntArray[4]` (включая `level.dat`, `playerdata/`, `data/`).
- **Регионы `.mca`:** распаковка чанков (`gzip`, `zlib`, uncompressed), правка `block_entities` (например, владельцев механизмов Powah) и `Entities` с пересборкой секторов по 4 КБ и атомарной заменой через `.tmp`.
- **Текстовые и модовые конфиги:** `.json`, `.snbt`, `.txt`, `.cfg`, `.ini`, `.toml`, `.properties`, `.yaml`, `.yml`, `.xml`, `.csv` + расширение списка через `--ext`.
- **Переименование файлов:** обход снизу вверх для файлов с UUID в названии.
- **Безопасность:** `--dry-run`, автоматический zip-бэкап в `_uuid_backups/` (отключается через `--no-backup`), фильтр по `--regions` и координатам чанков `--chunks`.
- **Логирование:** отдельные файлы `mc-uuid-migrator_YYYYMMDD_HHMMSS.log` рядом со скриптом и ротация через `--keep-logs`.

## Установка

```bash
git clone [https://github.com/](https://github.com/)InDigitalEx/mc-uuid-migrator.git
cd mc-uuid-migrator
pip install -r requirements.txt
