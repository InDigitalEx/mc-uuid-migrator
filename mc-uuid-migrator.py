import argparse
import datetime
import glob
import gzip
import io
import logging
import os
import re
import shutil
import struct
import uuid
import zlib

import nbtlib

SECTOR_BYTES = 4096
REGION_RE = re.compile(r"^r\.(-?\d+)\.(-?\d+)\.mca$", re.IGNORECASE)

DEFAULT_TEXT_EXTS = (
    ".json",
    ".snbt",
    ".txt",
    ".cfg",
    ".ini",
    ".toml",
    ".properties",
    ".yaml",
    ".yml",
    ".xml",
    ".csv",
)
NBT_EXTS = (".dat", ".dat_old", ".nbt")
SKIP_DIRS = {".git", "__pycache__", "logs", "crash-reports", "backups", "libraries", "versions"}

LOGGER = logging.getLogger("mc-uuid-migrator")


def cleanup_old_logs(log_dir: str, keep_logs: int) -> None:
    if keep_logs <= 0:
        return
    pattern = os.path.join(log_dir, "mc-uuid-migrator_*.log")
    files = sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)
    for old_file in files[keep_logs:]:
        try:
            os.remove(old_file)
            LOGGER.info(f"[LOG ROTATE] Удалён старый лог: {old_file}")
        except Exception as e:
            LOGGER.warning(f"[LOG ROTATE WARN] Не удалось удалить {old_file}: {e}")


def setup_logging(log_path: str, keep_logs: int = 0) -> logging.Logger:
    LOGGER.setLevel(logging.INFO)
    LOGGER.handlers.clear()

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    LOGGER.addHandler(console_handler)

    abs_log = os.path.abspath(log_path)
    log_dir = os.path.dirname(abs_log)
    os.makedirs(log_dir, exist_ok=True)

    file_handler = logging.FileHandler(abs_log, encoding="utf-8")
    file_handler.setFormatter(formatter)
    LOGGER.addHandler(file_handler)

    if keep_logs > 0:
        cleanup_old_logs(log_dir, keep_logs)

    return LOGGER


def uuid_to_int_array(u_str: str) -> list[int]:
    u_bytes = uuid.UUID(u_str).bytes
    return list(struct.unpack(">4i", u_bytes))


def chunk_to_region_name(cx: int, cz: int) -> str:
    return f"r.{cx >> 5}.{cz >> 5}.mca"


def parse_chunks_arg(chunks_arg: list[str] | None) -> set[str]:
    regions: set[str] = set()
    if not chunks_arg:
        return regions
    for item in chunks_arg:
        parts = [p.strip() for p in item.split(",")]
        if len(parts) != 2:
            raise ValueError(f"Неверный формат чанка '{item}', ожидается x,z")
        cx, cz = int(parts[0]), int(parts[1])
        regions.add(chunk_to_region_name(cx, cz))
    return regions


def replace_text_uuid(text: str, old_str: str, new_str: str) -> tuple[str, int]:
    old_low = old_str.lower()
    new_low = new_str.lower()
    count = 0

    if old_str in text:
        count += text.count(old_str)
        text = text.replace(old_str, new_str)
    if old_low in text:
        count += text.count(old_low)
        text = text.replace(old_low, new_low)
    return text, count


def replace_in_nbt(
    node,
    old_str: str,
    new_str: str,
    old_int: list[int],
    new_int: list[int],
    path_prefix: str = "",
    hits: list[str] | None = None,
) -> int:
    changes = 0
    old_low = old_str.lower()

    if isinstance(node, nbtlib.Compound):
        for k, v in list(node.items()):
            cur_path = f"{path_prefix}.{k}" if path_prefix else str(k)
            new_k = k
            if old_low in k.lower():
                new_k, c = replace_text_uuid(k, old_str, new_str)
                changes += c
                if hits is not None and len(hits) < 10:
                    hits.append(f"key:{cur_path}")

            if isinstance(v, nbtlib.String):
                s = str(v)
                if old_low in s.lower():
                    ns, c = replace_text_uuid(s, old_str, new_str)
                    if c:
                        v = nbtlib.String(ns)
                        changes += c
                        if hits is not None and len(hits) < 10:
                            hits.append(f"str:{cur_path}")
            elif isinstance(v, nbtlib.IntArray) and len(v) == 4:
                if list(v) == old_int:
                    v = nbtlib.IntArray(new_int)
                    changes += 1
                    if hits is not None and len(hits) < 10:
                        hits.append(f"int4:{cur_path}")
            elif isinstance(v, (nbtlib.Compound, nbtlib.List)):
                changes += replace_in_nbt(v, old_str, new_str, old_int, new_int, cur_path, hits)

            if new_k != k:
                del node[k]
                node[new_k] = v
                changes += 1
            else:
                node[k] = v

    elif isinstance(node, nbtlib.List):
        for i in range(len(node)):
            cur_path = f"{path_prefix}[{i}]"
            v = node[i]
            if isinstance(v, nbtlib.String):
                s = str(v)
                if old_low in s.lower():
                    ns, c = replace_text_uuid(s, old_str, new_str)
                    if c:
                        node[i] = nbtlib.String(ns)
                        changes += c
                        if hits is not None and len(hits) < 10:
                            hits.append(f"str:{cur_path}")
            elif isinstance(v, nbtlib.IntArray) and len(v) == 4:
                if list(v) == old_int:
                    node[i] = nbtlib.IntArray(new_int)
                    changes += 1
                    if hits is not None and len(hits) < 10:
                        hits.append(f"int4:{cur_path}")
            elif isinstance(v, (nbtlib.Compound, nbtlib.List)):
                changes += replace_in_nbt(v, old_str, new_str, old_int, new_int, cur_path, hits)

    return changes


def decompress_chunk(comp_type: int, data: bytes) -> bytes | None:
    if comp_type == 1:
        return gzip.decompress(data)
    if comp_type == 2:
        return zlib.decompress(data)
    if comp_type == 3:
        return data
    return None


def compress_chunk(comp_type: int, raw_nbt: bytes) -> bytes:
    if comp_type == 1:
        return gzip.compress(raw_nbt)
    if comp_type == 3:
        return raw_nbt
    return zlib.compress(raw_nbt, level=6)


def should_process_mca(filename: str, allowed_regions: set[str], has_filter: bool) -> bool:
    if not has_filter:
        return True
    return filename.lower() in allowed_regions


def process_mca_file(
    path: str,
    old_str: str,
    new_str: str,
    old_int: list[int],
    new_int: list[int],
    dry_run: bool,
    process_entities: bool,
) -> int:
    with open(path, "rb") as f:
        data = f.read()

    if len(data) < SECTOR_BYTES * 2:
        return 0

    locations = bytearray(data[:SECTOR_BYTES])
    timestamps = bytearray(data[SECTOR_BYTES : SECTOR_BYTES * 2])
    chunks: list[tuple[int, bytes] | None] = [None] * 1024

    total_changes = 0
    file_modified = False
    sample_hits: list[str] = []

    for idx in range(1024):
        offset_bytes = locations[idx * 4 : idx * 4 + 3]
        sector_count = locations[idx * 4 + 3]
        offset = (offset_bytes[0] << 16) | (offset_bytes[1] << 8) | offset_bytes[2]
        if offset == 0 or sector_count == 0:
            continue

        start = offset * SECTOR_BYTES
        if start + 5 > len(data):
            continue

        length = struct.unpack(">I", data[start : start + 4])[0]
        comp_type = data[start + 4]
        payload = data[start + 5 : start + 4 + length]

        raw_nbt = decompress_chunk(comp_type, payload)
        if raw_nbt is None:
            chunks[idx] = (comp_type, payload)
            continue

        try:
            nbt_file = nbtlib.File.parse(io.BytesIO(raw_nbt))
        except Exception:
            chunks[idx] = (comp_type, payload)
            continue

        root = nbt_file.root if hasattr(nbt_file, "root") else nbt_file
        chunk_changes = 0
        if isinstance(root, nbtlib.Compound):
            if "block_entities" in root:
                chunk_changes += replace_in_nbt(
                    root["block_entities"], old_str, new_str, old_int, new_int, "block_entities", sample_hits
                )
            if process_entities and "Entities" in root:
                chunk_changes += replace_in_nbt(
                    root["Entities"], old_str, new_str, old_int, new_int, "Entities", sample_hits
                )

        if chunk_changes > 0:
            file_modified = True
            total_changes += chunk_changes
            buf = io.BytesIO()
            nbt_file.write(buf)
            chunks[idx] = (comp_type, compress_chunk(comp_type, buf.getvalue()))
        else:
            chunks[idx] = (comp_type, payload)

    if not file_modified:
        return 0

    hits_preview = f" [{', '.join(sample_hits[:5])}]" if sample_hits else ""
    if dry_run:
        LOGGER.info(f"[DRY-RUN MCA] {path}: замен={total_changes}{hits_preview}")
        return total_changes

    out_chunks = bytearray()
    next_sector = 2

    for idx in range(1024):
        entry = chunks[idx]
        if entry is None:
            locations[idx * 4 : idx * 4 + 4] = b"\x00\x00\x00\x00"
            continue

        comp_type, payload = entry
        chunk_blob = struct.pack(">IB", len(payload) + 1, comp_type) + payload
        sectors_needed = (len(chunk_blob) + SECTOR_BYTES - 1) // SECTOR_BYTES
        padded = chunk_blob.ljust(sectors_needed * SECTOR_BYTES, b"\x00")

        out_chunks.extend(padded)
        locations[idx * 4 : idx * 4 + 3] = bytes([
            (next_sector >> 16) & 0xFF,
            (next_sector >> 8) & 0xFF,
            next_sector & 0xFF,
        ])
        locations[idx * 4 + 3] = sectors_needed & 0xFF
        next_sector += sectors_needed

    tmp_path = path + ".tmp"
    with open(tmp_path, "wb") as f:
        f.write(locations)
        f.write(timestamps)
        f.write(out_chunks)

    os.replace(tmp_path, path)
    LOGGER.info(f"[MCA OK] {path}: замен={total_changes}{hits_preview}")
    return total_changes


def create_backup(server_dir: str) -> str:
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_root = os.path.join(os.path.dirname(os.path.abspath(server_dir)), "_uuid_backups")
    os.makedirs(backup_root, exist_ok=True)
    archive_base = os.path.join(backup_root, f"{os.path.basename(os.path.abspath(server_dir))}_{stamp}")
    archive_path = shutil.make_archive(archive_base, "zip", root_dir=server_dir)
    LOGGER.info(f"[BACKUP] Создан архив: {archive_path}")
    return archive_path


def main() -> None:
    script_dir = os.path.dirname(os.path.abspath(__file__))
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    default_log = os.path.join(script_dir, f"mc-uuid-migrator_{stamp}.log")

    parser = argparse.ArgumentParser(
        description="Полная миграция UUID игрока по папке сервера Minecraft (NBT, .mca block_entities/Entities, тексты, имена файлов)."
    )
    parser.add_argument("--server-dir", required=True, help="Путь к корневой папке сервера (или папке мира)")
    parser.add_argument("--old-uuid", required=True, help="Старый UUID")
    parser.add_argument("--new-uuid", required=True, help="Новый UUID")
    parser.add_argument("--dry-run", action="store_true", help="Только показать изменения без записи на диск")
    parser.add_argument("--no-backup", action="store_true", help="Не создавать zip-бэкап перед запуском")
    parser.add_argument("--skip-mca", action="store_true", help="Не трогать файлы регионов .mca")
    parser.add_argument("--skip-entities", action="store_true", help="Не трогать Entities внутри .mca")
    parser.add_argument("--include-server-texts", action="store_true", help="Править текстовые/json конфиги во всей папке сервера")
    parser.add_argument("--ext", nargs="*", default=[], help="Дополнительные текстовые расширения (например .ini .log)")
    parser.add_argument("--regions", nargs="*", default=[], help="Список конкретных .mca файлов (например r.0.0.mca)")
    parser.add_argument("--chunks", nargs="*", default=[], help="Чанки x,z для фильтрации регионов (например 10,-4 11,-4)")
    parser.add_argument("--log-file", default=default_log, help="Путь к .log файлу (по умолчанию с датой рядом со скриптом)")
    parser.add_argument("--keep-logs", type=int, default=0, help="Оставлять N последних авто-логов (0 = без удаления)")
    args = parser.parse_args()

    log = setup_logging(args.log_file, keep_logs=args.keep_logs)

    old_uuid = str(uuid.UUID(args.old_uuid))
    new_uuid = str(uuid.UUID(args.new_uuid))
    old_low = old_uuid.lower()
    old_int = uuid_to_int_array(old_uuid)
    new_int = uuid_to_int_array(new_uuid)

    text_exts = tuple(
        dict.fromkeys(
            list(DEFAULT_TEXT_EXTS) + [e.lower() if e.startswith(".") else f".{e.lower()}" for e in args.ext]
        )
    )
    allowed_regions = {r.lower() for r in args.regions} | parse_chunks_arg(args.chunks)
    has_region_filter = len(allowed_regions) > 0

    server_dir = os.path.abspath(args.server_dir)
    if not os.path.isdir(server_dir):
        log.error(f"Папка не найдена: {server_dir}")
        raise SystemExit(1)

    log.info(f"Старт миграции: {old_uuid} -> {new_uuid}, сервер: {server_dir}, dry_run={args.dry_run}")
    log.info(f"Лог-файл: {os.path.abspath(args.log_file)}")

    if not args.dry_run and not args.no_backup:
        create_backup(server_dir)

    stats = {"nbt_files": 0, "mca_files": 0, "txt_files": 0, "renamed": 0, "total_changes": 0}

    for root, dirs, files in os.walk(server_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]

        for name in files:
            path = os.path.join(root, name)
            ext = os.path.splitext(name)[1].lower()

            if ext == ".mca":
                if args.skip_mca or not should_process_mca(name, allowed_regions, has_region_filter):
                    continue
                try:
                    c = process_mca_file(
                        path, old_uuid, new_uuid, old_int, new_int, args.dry_run, not args.skip_entities
                    )
                    if c > 0:
                        stats["mca_files"] += 1
                        stats["total_changes"] += c
                except Exception as e:
                    log.warning(f"[MCA SKIP] {path}: {e}")

            elif ext in NBT_EXTS:
                try:
                    nbt_file = nbtlib.load(path)
                    hits: list[str] = []
                    c = replace_in_nbt(nbt_file, old_uuid, new_uuid, old_int, new_int, "", hits)
                    if c > 0:
                        stats["nbt_files"] += 1
                        stats["total_changes"] += c
                        preview = f" [{', '.join(hits[:5])}]" if hits else ""
                        if args.dry_run:
                            log.info(f"[DRY-RUN NBT] {path}: замен={c}{preview}")
                        else:
                            nbt_file.save(path)
                            log.info(f"[NBT OK] {path}: замен={c}{preview}")
                except Exception as e:
                    log.warning(f"[NBT SKIP] {path}: {e}")

            elif ext in text_exts:
                rel = os.path.relpath(path, server_dir).lower()
                in_world_data = any(
                    k in rel for k in ("playerdata", "advancements", "stats", "ftbquests", "ftbteams", "ftbchunks", "serverconfig")
                )
                if not in_world_data and not args.include_server_texts:
                    continue
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        content = f.read()
                    if old_low in content.lower():
                        new_content, c = replace_text_uuid(content, old_uuid, new_uuid)
                        if c > 0:
                            stats["txt_files"] += 1
                            stats["total_changes"] += c
                            if args.dry_run:
                                log.info(f"[DRY-RUN TXT] {path}: замен={c}")
                            else:
                                with open(path, "w", encoding="utf-8") as f:
                                    f.write(new_content)
                                log.info(f"[TXT OK] {path}: замен={c}")
                except Exception as e:
                    log.warning(f"[TXT WARN] {path}: {e}")

    for root, dirs, files in os.walk(server_dir, topdown=False):
        if any(part in SKIP_DIRS for part in os.path.relpath(root, server_dir).split(os.sep)):
            continue
        for name in files:
            if old_low in name.lower():
                old_path = os.path.join(root, name)
                new_name, _ = replace_text_uuid(name, old_uuid, new_uuid)
                new_path = os.path.join(root, new_name)
                stats["renamed"] += 1
                if args.dry_run:
                    log.info(f"[DRY-RUN RENAME] {old_path} -> {new_name}")
                else:
                    if os.path.exists(new_path) and os.path.abspath(new_path) != os.path.abspath(old_path):
                        os.remove(new_path)
                    os.rename(old_path, new_path)
                    log.info(f"[RENAME] {old_path} -> {new_name}")

    log.info(
        f"Итог: NBT={stats['nbt_files']}, MCA={stats['mca_files']}, "
        f"TXT={stats['txt_files']}, переименовано={stats['renamed']}, всего замен={stats['total_changes']}"
    )


if __name__ == "__main__":
    main()
