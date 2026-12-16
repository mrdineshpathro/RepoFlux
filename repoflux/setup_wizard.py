"""Interactive first-time setup wizard for RepoFlux."""

from __future__ import annotations

import getpass
from collections.abc import Callable
from copy import deepcopy

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from repoflux import (
    APP_NAME,
    DEFAULT_BOT_USERNAME,
    GITHUB_PAT_URL,
    TELEGRAM_BOTFATHER_URL,
)
from repoflux.config import ConfigManager, Credentials, RepoFluxConfig
from repoflux.database import Database
from repoflux.github_api import GitHubAPIError, GitHubClient
from repoflux.service import ServiceError, ServiceManager
from repoflux.telegram_bot import TelegramBot, TelegramError
from repoflux.utils import is_termux, parse_duration_seconds

InputFn = Callable[[str], str]
SecretFn = Callable[[str], str]


def _prompt(label: str, default: str = "", input_fn: InputFn = input) -> str:
    suffix = f" [{default}]" if default else ""
    try:
        raw = input_fn(f"{label}{suffix}: ")
    except EOFError:
        return default
    val = raw.strip()
    return val if val else default


def _prompt_yes_no(label: str, default: bool = False, input_fn: InputFn = input) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        ans = _prompt(f"{label} ({hint})", "", input_fn=input_fn).lower()
        if not ans:
            return default
        if ans in {"y", "yes"}:
            return True
        if ans in {"n", "no"}:
            return False


def _prompt_secret(
    label: str, *, has_existing: bool = False, secret_fn: SecretFn = getpass.getpass
) -> str:
    hint = " (hidden; press Enter to keep existing)" if has_existing else " (hidden)"
    try:
        return secret_fn(f"{label}{hint}: ").strip()
    except EOFError:
        return ""


def run_setup_wizard(
    config_manager: ConfigManager,
    *,
    console: Console | None = None,
    input_fn: InputFn = input,
    secret_fn: SecretFn = getpass.getpass,
) -> RepoFluxConfig:
    """Guide the user through configuring credentials, categories, schedule, and startup."""
    out = console or Console()
    cfg = config_manager.ensure_initialized()
    data = deepcopy(cfg.data)
    creds = Credentials(
        github_token=cfg.credentials.github_token,
        telegram_bot_token=cfg.credentials.telegram_bot_token,
        telegram_chat_id=cfg.credentials.telegram_chat_id,
        telegram_bot_username=cfg.credentials.telegram_bot_username or DEFAULT_BOT_USERNAME,
        telegram_authorized_user_ids=list(cfg.credentials.telegram_authorized_user_ids),
    )

    out.print(
        Panel(
            f"[bold cyan]{APP_NAME} Interactive Setup Wizard[/bold cyan]\n\n"
            f"Private runtime directory: [white]{cfg.paths.home}[/white]\n"
            "Secrets are saved exclusively to your private .env file (permissions 0600)\n"
            "and are never displayed in terminal output or committed to Git.",
            border_style="cyan",
        )
    )

    # 1. GitHub Personal Access Token
    out.print("\n[bold cyan]Step 1/10 — GitHub Personal Access Token[/bold cyan]")
    out.print(
        "Create a read-only fine-grained token (Public repositories only; no write access needed):"
    )
    out.print(f"  [underline]{GITHUB_PAT_URL}[/underline]")
    out.print(
        "Leave empty only if you wish to test with low unauthenticated rate limits (60 req/hr)."
    )
    while True:
        entered_gh = _prompt_secret(
            "GitHub personal access token",
            has_existing=bool(creds.github_token),
            secret_fn=secret_fn,
        )
        candidate_gh = entered_gh if entered_gh else creds.github_token
        if not candidate_gh:
            if _prompt_yes_no("Continue without a GitHub token?", default=False, input_fn=input_fn):
                creds.github_token = ""  # nosec B105
                break
            continue
        out.print("Validating GitHub token...")
        try:
            with GitHubClient(token=candidate_gh, timeout_seconds=15, max_retries=0) as gh:
                info = gh.verify_authentication()
            who = info.get("login") or info.get("token_type")
            out.print(
                f"[green]✓ GitHub authenticated ({who}) — core quota "
                f"{info['core_remaining']}/{info['core_limit']}.[/green]"
            )
            creds.github_token = candidate_gh
            break
        except GitHubAPIError as exc:
            out.print(f"[red]✗ GitHub validation failed: {exc}[/red]")
            if _prompt_yes_no("Save anyway and continue?", default=False, input_fn=input_fn):
                creds.github_token = candidate_gh
                break

    # 2. Telegram Bot Token
    out.print("\n[bold cyan]Step 2/10 — Telegram Bot Token[/bold cyan]")
    out.print(
        f"Create or manage your bot using BotFather: [underline]{TELEGRAM_BOTFATHER_URL}[/underline]"
    )
    out.print(f"Configured default bot username: @{DEFAULT_BOT_USERNAME}")
    while True:
        entered_tg = _prompt_secret(
            "Telegram bot token",
            has_existing=bool(creds.telegram_bot_token),
            secret_fn=secret_fn,
        )
        candidate_tg = entered_tg if entered_tg else creds.telegram_bot_token
        if not candidate_tg:
            if _prompt_yes_no("Skip Telegram bot setup for now?", default=False, input_fn=input_fn):
                creds.telegram_bot_token = ""  # nosec B105
                data["telegram"]["enabled"] = False
                break
            continue
        out.print("Validating Telegram bot token...")
        try:
            with TelegramBot(candidate_tg, timeout_seconds=15) as bot:
                me = bot.verify_bot()
            uname = me.get("username") or DEFAULT_BOT_USERNAME
            out.print(f"[green]✓ Connected to Telegram bot @{uname}.[/green]")
            creds.telegram_bot_token = candidate_tg
            creds.telegram_bot_username = str(uname).lstrip("@")
            data["telegram"]["bot_username"] = creds.telegram_bot_username
            data["telegram"]["enabled"] = True
            break
        except TelegramError as exc:
            out.print(f"[red]✗ Telegram validation failed: {exc}[/red]")
            if _prompt_yes_no("Save anyway and continue?", default=False, input_fn=input_fn):
                creds.telegram_bot_token = candidate_tg
                break

    # 3. Telegram Chat ID
    out.print("\n[bold cyan]Step 3/10 — Telegram Chat ID[/bold cyan]")
    out.print(
        "How to obtain your authorized chat ID:\n"
        f"  1. Open Telegram and send /start to @{creds.telegram_bot_username}.\n"
        "  2. Either allow RepoFlux to check recent updates from your bot below,\n"
        "     or enter your numeric private/group/channel chat ID directly."
    )
    if (
        creds.telegram_bot_token
        and not creds.telegram_chat_id
        and _prompt_yes_no(
            "Auto-detect chat ID after you send /start to the bot?",
            default=False,
            input_fn=input_fn,
        )
    ):
        try:
            with TelegramBot(creds.telegram_bot_token, timeout_seconds=10) as bot:
                updates = bot.get_updates(timeout=1, limit=10)
            detected = [
                str((u.get("message") or {}).get("chat", {}).get("id"))
                for u in reversed(updates)
                if (u.get("message") or {}).get("chat", {}).get("id") is not None
            ]
            if detected:
                creds.telegram_chat_id = detected[0]
                out.print(f"[green]✓ Detected chat ID: {creds.telegram_chat_id}[/green]")
            else:
                out.print(
                    "[yellow]No recent messages found yet; enter the chat ID manually.[/yellow]"
                )
        except TelegramError as exc:
            out.print(f"[yellow]Could not auto-detect chat ID: {exc}[/yellow]")

    while creds.telegram_bot_token:
        chat_id = _prompt("Telegram chat ID", creds.telegram_chat_id, input_fn=input_fn)
        if not chat_id:
            if _prompt_yes_no("Skip chat ID for now?", default=False, input_fn=input_fn):
                break
            continue
        try:
            with TelegramBot(creds.telegram_bot_token, timeout_seconds=15) as bot:
                chat_info = bot.verify_chat(chat_id)
            out.print(f"[green]✓ Verified Telegram chat (type: {chat_info.get('type')}).[/green]")
            creds.telegram_chat_id = chat_id
            break
        except TelegramError as exc:
            out.print(f"[red]✗ Chat verification failed: {exc}[/red]")
            if _prompt_yes_no("Save anyway and continue?", default=False, input_fn=input_fn):
                creds.telegram_chat_id = chat_id
                break

    # 4. Discovery Categories
    out.print("\n[bold cyan]Step 4/10 — Discovery Categories[/bold cyan]")
    registry = cfg.categories_registry
    categories = registry.load()
    table = Table(show_header=True, header_style="bold magenta")
    table.add_column("#", width=3, justify="right")
    table.add_column("Enabled", width=8)
    table.add_column("ID")
    table.add_column("Name")
    for idx, cat in enumerate(categories, start=1):
        table.add_row(
            str(idx), "[green]yes[/green]" if cat.enabled else "[dim]no[/dim]", cat.id, cat.name
        )
    out.print(table)
    toggle_raw = _prompt(
        "Enter comma-separated numbers to toggle (or press Enter to keep current)",
        "",
        input_fn=input_fn,
    )
    if toggle_raw:
        for tok in toggle_raw.split(","):
            tok = tok.strip()
            if tok.isdigit():
                i = int(tok) - 1
                if 0 <= i < len(categories):
                    categories[i].enabled = not categories[i].enabled
        registry.save(categories)
        out.print(
            f"[green]✓ Saved {sum(1 for c in categories if c.enabled)} enabled categories.[/green]"
        )

    # 5. Discovery Interval
    out.print("\n[bold cyan]Step 5/10 — Discovery Interval[/bold cyan]")
    cur_interval = str(data["discovery"]["scan_interval_seconds"])
    while True:
        raw_int = _prompt(
            "Scan interval (seconds or e.g. 6h, 12h, 30m; default 21600 = 6h / 4 scans per day)",
            cur_interval,
            input_fn=input_fn,
        )
        try:
            secs = parse_duration_seconds(raw_int)
            if 60 <= secs <= 7 * 86400:
                data["discovery"]["scan_interval_seconds"] = secs
                break
            out.print("[red]Enter an interval between 60s and 604800s (7d).[/red]")
        except ValueError as exc:
            out.print(f"[red]{exc}[/red]")

    # 6. Maximum Repositories Per Scan
    out.print("\n[bold cyan]Step 6/10 — Maximum Repositories Per Scan[/bold cyan]")
    cur_limit = str(data["discovery"]["max_repositories_per_scan"])
    while True:
        raw_lim = _prompt(
            "Max selected repositories per scan (1-100)", cur_limit, input_fn=input_fn
        )
        if raw_lim.isdigit() and 1 <= int(raw_lim) <= 100:
            data["discovery"]["max_repositories_per_scan"] = int(raw_lim)
            break
        out.print("[red]Enter an integer between 1 and 100.[/red]")

    # 7. Screenshot Theme
    out.print("\n[bold cyan]Step 7/10 — Screenshot Theme[/bold cyan]")
    while True:
        theme = _prompt(
            "GitHub screenshot theme (dark/light)",
            str(data["screenshot"]["theme"]),
            input_fn=input_fn,
        ).lower()
        if theme in {"dark", "light"}:
            data["screenshot"]["theme"] = theme
            break
        out.print("[red]Choose 'dark' or 'light'.[/red]")

    # 8. Screenshot Storage Location
    out.print("\n[bold cyan]Step 8/10 — Screenshot Storage Location[/bold cyan]")
    cur_dir = str(data["storage"].get("repositories_dir") or cfg.paths.repositories_dir)
    chosen_dir = _prompt("Repository & screenshot storage directory", cur_dir, input_fn=input_fn)
    if chosen_dir and chosen_dir != str(cfg.paths.home / "repositories"):
        data["storage"]["repositories_dir"] = chosen_dir
    else:
        data["storage"]["repositories_dir"] = None

    # 9. Automatic Startup Preference
    out.print("\n[bold cyan]Step 9/10 — Automatic Startup[/bold cyan]")
    want_boot = _prompt_yes_no(
        "Enable automatic startup on device reboot (Termux:Boot / user systemd)?",
        default=is_termux(),
        input_fn=input_fn,
    )

    # 10. Optional Update Preferences
    out.print("\n[bold cyan]Step 10/10 — Software Update Preferences[/bold cyan]")
    while True:
        channel = _prompt(
            "Release channel (stable/beta)", str(data["updates"]["channel"]), input_fn=input_fn
        ).lower()
        if channel in {"stable", "beta"}:
            data["updates"]["channel"] = channel
            break
        out.print("[red]Choose 'stable' or 'beta'.[/red]")
    data["updates"]["automatic_check"] = _prompt_yes_no(
        "Automatically check GitHub Releases for updates?",
        default=bool(data["updates"].get("automatic_check", True)),
        input_fn=input_fn,
    )
    data["updates"]["automatic_install"] = False

    # Persist configuration & credentials
    config_manager.save_config_dict(data)
    config_manager.save_credentials(creds)
    updated_cfg = config_manager.load(ensure_dirs=True)
    db = Database(updated_cfg.paths.db_file)
    try:
        db.initialize()
        if want_boot:
            svc = ServiceManager(updated_cfg, config_manager, db)
            try:
                path = svc.enable_boot(use_systemd=not is_termux())
                out.print(f"[green]✓ Boot integration installed: {path}[/green]")
            except ServiceError as exc:
                out.print(f"[yellow]Boot setup note: {exc}[/yellow]")
    finally:
        db.close()

    out.print(
        Panel(
            "[bold green]Setup complete![/bold green]\n\n"
            f"Config: {updated_cfg.paths.config_file}\n"
            f"Secrets: {updated_cfg.paths.env_file} (mode 0600, values hidden)\n"
            f"Database: {updated_cfg.paths.db_file}\n"
            f"Storage: {updated_cfg.paths.repositories_dir}\n\n"
            "Next steps:\n"
            "  repoflux doctor\n"
            "  repoflux test-github\n"
            "  repoflux test-telegram\n"
            "  repoflux start",
            border_style="green",
        )
    )
    return updated_cfg
