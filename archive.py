#!/usr/bin/env python3
"""
Telegram Group Media Archiver
Archives all files/media from a Telegram group, including restricted ones.
Uses Telethon (MTProto user client) which bypasses UI-level download restrictions.
"""

import asyncio
import os
import sys
import argparse
import logging
from pathlib import Path
from datetime import datetime

from telethon import TelegramClient
from telethon.tl.types import (
    MessageMediaPhoto,
    MessageMediaDocument,
    DocumentAttributeFilename,
    DocumentAttributeVideo,
    DocumentAttributeAudio,
)
from telethon.errors import FloodWaitError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


def get_filename(message) -> str:
    """Derive a meaningful filename from a message's media."""
    date_prefix = message.date.strftime("%Y%m%d_%H%M%S")

    if isinstance(message.media, MessageMediaPhoto):
        return f"{date_prefix}_photo_{message.id}.jpg"

    if isinstance(message.media, MessageMediaDocument):
        doc = message.media.document
        for attr in doc.attributes:
            if isinstance(attr, DocumentAttributeFilename) and attr.file_name:
                # Prepend date+id to avoid collisions
                return f"{date_prefix}_{message.id}_{attr.file_name}"
        # Fallback: derive extension from mime type
        mime = getattr(doc, "mime_type", "") or ""
        ext = mime.split("/")[-1] if "/" in mime else "bin"
        # Common mime → extension fixes
        ext_map = {"jpeg": "jpg", "mpeg": "mp3", "quicktime": "mov", "x-matroska": "mkv"}
        ext = ext_map.get(ext, ext)
        media_type = "video" if "video" in mime else ("audio" if "audio" in mime else "file")
        return f"{date_prefix}_{media_type}_{message.id}.{ext}"

    return f"{date_prefix}_unknown_{message.id}.bin"


def _entity_label(entity) -> str:
    """Return a human-readable label for a User, Chat, or Channel."""
    if getattr(entity, "title", None):
        return entity.title
    first = getattr(entity, "first_name", "") or ""
    last = getattr(entity, "last_name", "") or ""
    name = f"{first} {last}".strip()
    username = getattr(entity, "username", None)
    if username:
        name = f"{name} (@{username})" if name else f"@{username}"
    return name or "(unknown)"


async def list_chats(client: TelegramClient) -> None:
    """List all accessible dialogs (DMs, groups, channels)."""
    log.info("Your accessible chats:")
    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        log.info("  %s (ID: %d)", _entity_label(entity), entity.id)


async def archive(client: TelegramClient, group: str, output_dir: Path,
                  min_id: int, max_id: int, dry_run: bool, list_only: bool = False) -> None:
    if list_only:
        await list_chats(client)
        return

    log.info("Resolving entity: %s", group)
    entity = None

    # Numeric IDs need the dialog cache to be populated before get_entity()
    # can resolve them — otherwise Telethon raises ValueError. Walking
    # iter_dialogs() warms the cache and also lets us match DMs by name/username.
    is_numeric = group.lstrip("-").isdigit()
    target_id = int(group) if is_numeric else None

    async for dialog in client.iter_dialogs():
        e = dialog.entity
        if target_id is not None and e.id == target_id:
            entity = e
            break
        if target_id is None:
            if getattr(e, "title", None) == group:
                entity = e
                break
            if getattr(e, "username", None) == group.lstrip("@"):
                entity = e
                break

    # Fallback: try direct lookup (handles usernames not in recent dialogs)
    if not entity and not is_numeric:
        try:
            entity = await client.get_entity(group)
        except ValueError:
            pass

    if not entity:
        log.error("Cannot find chat '%s'. Run with --list-chats to see your accessible chats.", group)
        sys.exit(1)

    group_title = _entity_label(entity)
    log.info("Archiving from: %s", group_title)
    
    output_dir = output_dir / group_title
    output_dir.mkdir(parents=True, exist_ok=True)

    kwargs = {}
    if min_id:
        kwargs["min_id"] = min_id
    if max_id:
        kwargs["max_id"] = max_id

    total = 0
    skipped = 0
    downloaded = 0

    async for message in client.iter_messages(entity, reverse=True, **kwargs):
        if not message.media:
            continue
        if not isinstance(message.media, (MessageMediaPhoto, MessageMediaDocument)):
            continue

        total += 1
        filename = get_filename(message)
        dest = output_dir / filename

        if dest.exists():
            log.debug("Skip (exists): %s", filename)
            skipped += 1
            continue

        if dry_run:
            log.info("[DRY RUN] Would download: %s", filename)
            continue

        log.info("Downloading [msg %d]: %s", message.id, filename)
        try:
            await client.download_media(message, file=str(dest))
            downloaded += 1
            log.info("  Saved → %s", dest)
        except FloodWaitError as e:
            log.warning("FloodWait: sleeping %ds", e.seconds)
            await asyncio.sleep(e.seconds)
            # Retry once after flood wait
            await client.download_media(message, file=str(dest))
            downloaded += 1
        except Exception as exc:
            log.error("  Failed to download msg %d: %s", message.id, exc)

    log.info(
        "Done. Total media found: %d | Downloaded: %d | Skipped (already exists): %d",
        total, downloaded, skipped,
    )


def parse_args():
    parser = argparse.ArgumentParser(
        description="Archive all media from a Telegram group (bypasses download restrictions)."
    )
    parser.add_argument("group", nargs="?", help="Group/channel username (e.g. mygroupname) or numeric ID")
    parser.add_argument(
        "-o", "--output", default="archive",
        help="Output directory (default: ./archive)",
    )
    parser.add_argument(
        "--api-id", default=os.environ.get("TG_API_ID"),
        help="Telegram API ID (or set TG_API_ID env var)",
    )
    parser.add_argument(
        "--api-hash", default=os.environ.get("TG_API_HASH"),
        help="Telegram API Hash (or set TG_API_HASH env var)",
    )
    parser.add_argument(
        "--session", default="archiver",
        help="Telethon session file name (default: archiver)",
    )
    parser.add_argument(
        "--min-id", type=int, default=0,
        help="Only fetch messages with ID >= this value",
    )
    parser.add_argument(
        "--max-id", type=int, default=0,
        help="Only fetch messages with ID <= this value",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="List files that would be downloaded without actually downloading",
    )
    parser.add_argument(
        "--list-chats", action="store_true",
        help="List all your accessible groups/channels and exit",
    )
    return parser.parse_args()


async def main():
    args = parse_args()

    if not args.api_id or not args.api_hash:
        log.error(
            "API credentials missing. Set TG_API_ID / TG_API_HASH env vars "
            "or pass --api-id / --api-hash.\n"
            "Get them at https://my.telegram.org/apps"
        )
        sys.exit(1)

    if args.list_chats:
        async with TelegramClient(args.session, int(args.api_id), args.api_hash) as client:
            await archive(client=client, group="", output_dir=Path("."), min_id=0, max_id=0, dry_run=False, list_only=True)
        return

    if not args.group:
        log.error("Group name/ID is required. Use --list-chats to see your accessible groups.")
        sys.exit(1)

    output_dir = Path(args.output)

    async with TelegramClient(args.session, int(args.api_id), args.api_hash) as client:
        await archive(
            client=client,
            group=args.group,
            output_dir=output_dir,
            min_id=args.min_id,
            max_id=args.max_id,
            dry_run=args.dry_run,
        )


if __name__ == "__main__":
    asyncio.run(main())
