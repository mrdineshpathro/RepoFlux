"""Smart, configurable repository quality filter with allowlists and blocklists.

Metadata checks reduce noise (empty, abandoned, tutorial-only, spam, mirror candidates),
but repository metadata NEVER proves that software is safe, benign, or bug-free.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from repoflux.utils import parse_iso, utc_now

_TUTORIAL_RE = re.compile(
    r"\b(?:tutorial|tutorials|awesome-[a-z0-9-]+|cheatsheet|cheat-sheet|study-notes|"
    r"course-notes|roadmap|interview-questions|homework|bootcamp|learn-[a-z0-9-]+|"
    r"ebook|ebooks|books-pdf|my-first-repo|hello-world|dotfiles)\b",
    re.IGNORECASE,
)

_SPAM_RE = re.compile(
    r"(?:free\s+nitro|discord\s+nitro\s+gen|free\s+robux|crack\s+download|keygen|"
    r"crypto\s+drainer|seed\s+phrase|wallet\s+stealer|cheat\s+undetected|aimbot\s+free|"
    r"whatsapp\s+hack|instagram\s+hack\s+free|followers\s+generator|tiktok\s+views\s+bot|"
    r"airdrop\s+claim\s+bot|solana\s+sniper\s+free)",
    re.IGNORECASE,
)

_MIRROR_DESC_RE = re.compile(
    r"\b(?:mirror\s+of|unofficial\s+mirror|read-only\s+mirror|synced\s+from|auto-mirror)\b",
    re.IGNORECASE,
)


def compute_mirror_signature(repo: dict[str, Any]) -> str | None:
    """Compute a conservative normalized public-metadata signature for mirror detection.

    Requires a sufficiently informative description (or homepage + name) so unrelated
    repositories with similar short names are NOT flagged as duplicates.
    """
    desc = re.sub(r"[^a-z0-9]+", " ", str(repo.get("description") or "").lower()).strip()
    homepage = str(repo.get("homepage") or "").strip().lower().rstrip("/")
    name = re.sub(r"[^a-z0-9]+", "", str(repo.get("name") or "").lower())
    lang = str(repo.get("language") or "").strip().lower()
    if len(desc) >= 40 and len(name) >= 4:
        basis = f"n={name}|d={desc[:160]}|l={lang}"
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]
    if homepage.startswith(("https://", "http://")) and len(name) >= 4 and len(desc) >= 20:
        basis = f"n={name}|h={homepage}|d={desc[:100]}"
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]
    return None


@dataclass(frozen=True)
class FilterDecision:
    """Outcome of evaluating one repository against quality filters and lists."""

    accepted: bool
    reasons: list[str] = field(default_factory=list)
    mirror_of_github_id: int | None = None
    allowlisted: bool = False
    mirror_signature: str | None = None

    @property
    def summary(self) -> str:
        return "; ".join(self.reasons) if self.reasons else "accepted"


class QualityFilter:
    """Configurable filter engine with allowlists, blocklists, and rejection reasons."""

    def __init__(
        self,
        filter_config: dict[str, Any] | None = None,
        *,
        discovery_config: dict[str, Any] | None = None,
        db: Any | None = None,
    ) -> None:
        self.cfg = filter_config or {}
        self.disc = discovery_config or {}
        self.db = db

    def _collect_lists(self, list_kind: str) -> dict[str, set[str]]:
        """Collect merged config + SQLite allowlist or blocklist entries."""
        buckets: dict[str, set[str]] = {
            "owner": set(),
            "organization": set(),
            "repository": set(),
            "github_id": set(),
            "topic": set(),
            "keyword": set(),
            "language": set(),
        }
        src = self.cfg.get(list_kind, {}) or {}
        key_map = {
            "usernames": "owner",
            "owners": "owner",
            "organizations": "organization",
            "orgs": "organization",
            "repositories": "repository",
            "repo_names": "repository",
            "repo_ids": "github_id",
            "github_ids": "github_id",
            "topics": "topic",
            "keywords": "keyword",
            "languages": "language",
        }
        for cfg_key, bucket in key_map.items():
            for item in src.get(cfg_key, []) or []:
                val = str(item).strip().lower()
                if val:
                    buckets[bucket].add(val)

        if list_kind == "blocklist":
            for o in self.disc.get("excluded_owners", []) or []:
                buckets["owner"].add(str(o).strip().lower())
            for t in self.disc.get("excluded_topics", []) or []:
                buckets["topic"].add(str(t).strip().lower())

        if self.db is not None and hasattr(self.db, "list_blocklist"):
            db_kind = "allow" if list_kind in {"allow", "allowlist"} else "block"
            type_aliases = {
                "username": "owner",
                "user": "owner",
                "developer": "owner",
                "org": "organization",
                "repo": "repository",
            }
            for row in self.db.list_blocklist(list_kind=db_kind):
                raw_type = str(row.get("entry_type", "")).strip().lower()
                etype = type_aliases.get(raw_type, raw_type)
                eval_s = str(row.get("value", "")).strip().lower()
                if etype in buckets and eval_s:
                    buckets[etype].add(eval_s)
        return buckets

    @staticmethod
    def _matches_list(repo: dict[str, Any], buckets: dict[str, set[str]]) -> list[str]:
        hits: list[str] = []
        gid = str(repo.get("github_id", ""))
        owner = str(repo.get("owner", "")).lower()
        name = str(repo.get("name", "")).lower()
        full_name = str(repo.get("full_name", "")).lower()
        lang = str(repo.get("language") or "").lower()
        topics = {str(t).lower() for t in repo.get("topics", [])}
        haystack = f"{full_name} {repo.get('description') or ''} {' '.join(topics)}".lower()

        if gid and gid in buckets["github_id"]:
            hits.append(f"github_id:{gid}")
        if owner in buckets["owner"]:
            hits.append(f"owner:{owner}")
        if owner in buckets["organization"]:
            hits.append(f"organization:{owner}")
        if full_name in buckets["repository"] or name in buckets["repository"]:
            hits.append(f"repository:{full_name}")
        for t in sorted(topics.intersection(buckets["topic"])):
            hits.append(f"topic:{t}")
        if lang and lang in buckets["language"]:
            hits.append(f"language:{lang}")
        for kw in sorted(buckets["keyword"]):
            if kw and kw in haystack:
                hits.append(f"keyword:{kw}")
        return hits

    def evaluate(
        self,
        repo: dict[str, Any],
        *,
        matched_category_ids: list[str] | None = None,
        require_category_match: bool = False,
        minimum_stars: int | None = None,
        now: datetime | None = None,
    ) -> FilterDecision:
        ref_now = now or utc_now()
        enabled = bool(self.cfg.get("enabled", True))
        mirror_sig = (
            compute_mirror_signature(repo) if self.cfg.get("detect_mirrors", True) else None
        )

        block_buckets = self._collect_lists("blocklist")
        allow_buckets = self._collect_lists("allowlist")

        # Blocklists always take precedence over allowlists and other heuristics.
        block_hits = self._matches_list(repo, block_buckets)
        if block_hits:
            return FilterDecision(
                False,
                [f"blocklisted ({', '.join(block_hits)})"],
                mirror_signature=mirror_sig,
            )

        # Allowlist bypasses heuristic rejections (but NOT private/disabled safety guards).
        if repo.get("is_disabled") and self.disc.get("exclude_disabled", True):
            return FilterDecision(False, ["disabled repository"], mirror_signature=mirror_sig)

        allow_hits = self._matches_list(repo, allow_buckets)
        if allow_hits:
            return FilterDecision(
                True,
                [f"allowlisted ({', '.join(allow_hits)})"],
                allowlisted=True,
                mirror_signature=mirror_sig,
            )

        reasons: list[str] = []
        if self.disc.get("exclude_forks", True) and repo.get("is_fork"):
            reasons.append("fork excluded")
        if self.disc.get("exclude_archived", True) and repo.get("is_archived"):
            reasons.append("archived repository")
        if self.disc.get("exclude_empty", True) and int(repo.get("size_kb", 0)) <= 0:
            reasons.append("empty repository (size=0)")

        min_stars = (
            int(self.disc.get("minimum_stars", 10)) if minimum_stars is None else int(minimum_stars)
        )
        if int(repo.get("stars", 0)) < min_stars:
            reasons.append(f"below minimum stars ({repo.get('stars', 0)} < {min_stars})")

        langs = {str(x).lower() for x in self.disc.get("languages", []) or []}
        if langs and (repo.get("language") or "").lower() not in langs:
            reasons.append(f"language '{repo.get('language')}' outside filter")

        required_topics = {str(t).lower() for t in self.disc.get("topics", []) or []}
        repo_topics = {str(t).lower() for t in repo.get("topics", [])}
        if required_topics and not required_topics.intersection(repo_topics):
            reasons.append("missing required topic")

        if self.disc.get("created_after"):
            cutoff = parse_iso(str(self.disc["created_after"]))
            created = parse_iso(repo.get("repo_created_at"))
            if cutoff and created and created < cutoff:
                reasons.append("created before cutoff")
        if self.disc.get("pushed_within_days"):
            cutoff = ref_now - timedelta(days=int(self.disc["pushed_within_days"]))
            pushed = parse_iso(repo.get("repo_pushed_at"))
            if pushed and pushed < cutoff:
                reasons.append("not pushed within required window")

        if enabled:
            abandoned_days = self.cfg.get("abandoned_days", 540)
            if self.cfg.get("exclude_abandoned", True) and abandoned_days:
                pushed = parse_iso(repo.get("repo_pushed_at"))
                if pushed and (ref_now - pushed).days > int(abandoned_days):
                    reasons.append(f"abandoned (no push in {(ref_now - pushed).days} days)")

            desc = str(repo.get("description") or "").strip()
            name = str(repo.get("name") or "").strip()
            text = f"{name} {desc} {' '.join(repo_topics)}"

            if self.cfg.get("exclude_missing_docs", False):
                if repo.get("has_readme") is False:
                    reasons.append("missing README documentation")
                elif not desc and repo.get("has_readme") is not True:
                    reasons.append("missing description and documentation")

            if self.cfg.get("exclude_tutorials", False) and _TUTORIAL_RE.search(text):
                reasons.append("tutorial/notes-only repository heuristic")

            if self.cfg.get("exclude_spam", True) and _SPAM_RE.search(text):
                reasons.append("suspected spam metadata heuristic")

            if self.cfg.get("exclude_misleading", True):
                if len(repo_topics) >= 18 and len(desc) < 15:
                    reasons.append(
                        "misleading metadata heuristic (excessive topics, sparse description)"
                    )
                elif (
                    int(repo.get("stars", 0)) >= 500
                    and int(repo.get("size_kb", 0)) <= 2
                    and not desc
                ):
                    reasons.append("misleading metadata heuristic (tiny empty-like high-star repo)")

            if self.cfg.get("exclude_mirrors", False) and _MIRROR_DESC_RE.search(desc):
                reasons.append("explicit mirror description")

            if require_category_match and not matched_category_ids:
                reasons.append("outside selected categories")

        mirror_of: int | None = None
        if (
            enabled
            and mirror_sig
            and self.cfg.get("detect_mirrors", True)
            and self.db is not None
            and hasattr(self.db, "find_potential_mirror")
        ):
            match = self.db.find_potential_mirror(
                mirror_sig, exclude_github_id=int(repo["github_id"])
            )
            if match is not None:
                mirror_of = int(match["github_id"]) if isinstance(match, dict) else int(match)
                if self.cfg.get("exclude_mirrors", False):
                    reasons.append(f"potential duplicate mirror of github_id={mirror_of}")

        return FilterDecision(
            accepted=len(reasons) == 0,
            reasons=reasons,
            mirror_of_github_id=mirror_of,
            mirror_signature=mirror_sig,
        )
