"""DB-driven configuration access: providers, profiles, rulesets, taxonomies, prompts.

Code asks for config BY KEY; values live in PostgreSQL (seeded from config/seed/**/*.yaml, editable in the
admin UI, versioned). Nothing domain-specific is hardcoded in stage code.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from eidos.db.models import (
    ConfigAudit,
    ConfigRuleSet,
    ModelProvider,
    ProcessingProfile,
    PromptAssignment,
    PromptTemplate,
    TaxonomyType,
)
from eidos.db.session import session_scope

SEED_DIR = Path(__file__).resolve().parents[3] / "config" / "seed"


# ---------------------------------------------------------------------------------------------- readers
def _in_run() -> bool:
    """Run snapshot hook (eidos.runs): inside a run worker (env EIDOS_RUN_ID) providers, profiles and prompt
    templates come from the run's config_snapshot, so Admin edits only affect new runs."""
    import os

    return bool((os.environ.get("EIDOS_RUN_ID") or "").strip())


def get_provider(key: str, s: Session | None = None) -> ModelProvider | None:
    if _in_run():  # run snapshot hook
        from eidos.runs.snapshot import snapshot_provider

        snap = snapshot_provider(key)
        if snap is not None:
            return snap
    """The EFFECTIVE provider (Admin > .env > seed, see eidos.providers.resolve): a detached copy of the row,
    never the row itself (edit rows through ui_data.write / the Admin API)."""
    def q(sess):
        from eidos.providers.resolve import effective_provider

        row = sess.scalar(select(ModelProvider).where(ModelProvider.provider_key == key,
                                                      ModelProvider.active.is_(True)))
        return effective_provider(row, sess) if row is not None else None
    if s is not None:
        return q(s)
    with session_scope() as sess:
        return q(sess)


def get_ruleset(key: str, s: Session | None = None) -> list[dict]:
    """Rules of the highest active version (empty list if not configured)."""
    def q(sess):
        rs = sess.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == key,
                                                     ConfigRuleSet.active.is_(True))
                         .order_by(ConfigRuleSet.version.desc()).limit(1))
        return list(rs.rules) if rs else []
    if s is not None:
        return q(s)
    with session_scope() as sess:
        return q(sess)


def get_profile(key: str = "generic", s: Session | None = None) -> dict:
    if _in_run():  # run snapshot hook
        from eidos.runs.snapshot import snapshot_profile

        snap = snapshot_profile(key)
        if snap is not None:
            return snap
    def q(sess):
        p = sess.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == key,
                                                        ProcessingProfile.active.is_(True))
                        .order_by(ProcessingProfile.version.desc()).limit(1))
        return {"id": str(p.id), "key": p.profile_key, "version": p.version, **(p.settings or {})} if p else {}
    if s is not None:
        return q(s)
    with session_scope() as sess:
        return q(sess)


def get_taxonomy(taxonomy: str, s: Session | None = None) -> list[dict]:
    def q(sess):
        rows = sess.scalars(select(TaxonomyType).where(TaxonomyType.taxonomy == taxonomy,
                                                       TaxonomyType.active.is_(True)))
        return [{"key": r.key, "label": r.label, "parent_key": r.parent_key, "description": r.description,
                 **(r.attributes or {})} for r in rows]
    if s is not None:
        return q(s)
    with session_scope() as sess:
        return q(sess)


@dataclass
class ResolvedPrompt:
    template_id: str
    prompt_key: str
    version: int
    system_prompt: str
    user_prompt: str
    output_schema: dict
    rendered_hash: str


def get_prompt(prompt_key: str, variables: dict, *, domain: str | None = None,
               object_type: str | None = None, s: Session | None = None) -> ResolvedPrompt | None:
    """Most specific active assignment (domain/object_type match) else latest active template by key.
    Variables are substituted with str.format_map on {var} placeholders. Document text is passed ONLY as
    variable values - it can never change which prompt/settings are used."""
    def q(sess):
        tpl = None
        if _in_run():  # run snapshot hook: the template pinned when the run was created
            from eidos.runs.snapshot import snapshot_prompt_template

            tpl = snapshot_prompt_template(sess, prompt_key, domain, object_type)
        asg = [] if tpl is not None else sess.scalars(
            select(PromptAssignment).where(PromptAssignment.prompt_key == prompt_key,
                                           PromptAssignment.active.is_(True))
            .order_by(PromptAssignment.priority)).all()
        for a in asg:
            if (a.domain in (None, domain)) and (a.object_type in (None, object_type)):
                tpl = sess.get(PromptTemplate, a.prompt_template_id)
                break
        if tpl is None:
            tpl = sess.scalar(select(PromptTemplate).where(PromptTemplate.prompt_key == prompt_key,
                                                           PromptTemplate.status == "active")
                              .order_by(PromptTemplate.version.desc()).limit(1))
        if tpl is None:
            return None

        class _Safe(dict):
            def __missing__(self, k):
                return "{" + k + "}"

        vars_ = _Safe({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                       for k, v in variables.items()})
        user = tpl.user_prompt_template.format_map(vars_)
        system = tpl.system_prompt.format_map(vars_)
        h = hashlib.sha256((system + "\n" + user).encode()).hexdigest()
        return ResolvedPrompt(str(tpl.id), tpl.prompt_key, tpl.version, system, user,
                              tpl.output_schema or {}, h)
    if s is not None:
        return q(s)
    with session_scope() as sess:
        return q(sess)


# ---------------------------------------------------------------------------------------------- seeding
def load_seed(seed_dir: Path = SEED_DIR, overwrite: bool = False) -> dict:
    """Load every YAML under config/seed (recursively; a single file path also works). Each file may contain
    any of the top-level keys: providers, profiles, taxonomies, rulesets, prompts.

    Idempotent and safe to run concurrently: each item is written in its own savepoint, so a row created
    meanwhile by another process is skipped instead of failing the whole seed. Existing (key, version) rows
    are kept unless overwrite=True (an audit row is written for every change). The same (key, version)
    defined in two different files is reported under "duplicates" (first file wins)."""
    seed_dir = Path(seed_dir)
    counts: dict = {"providers": 0, "profiles": 0, "taxonomies": 0, "rulesets": 0, "prompts": 0,
                    "skipped_conflicts": 0, "duplicates": []}
    if seed_dir.is_file():
        files = [seed_dir]
    else:
        files = sorted(seed_dir.rglob("*.yaml")) + sorted(seed_dir.rglob("*.yml"))
    seen: dict[tuple, str] = {}

    def first_definition(ident: tuple, f: Path) -> bool:
        if ident in seen and seen[ident] != str(f):
            counts["duplicates"].append({"item": "/".join(map(str, ident)), "kept": seen[ident], "ignored": str(f)})
            return False
        seen.setdefault(ident, str(f))
        return True

    def guarded(s: Session, fn) -> None:
        try:
            with s.begin_nested():
                fn()
        except IntegrityError:
            counts["skipped_conflicts"] += 1

    with session_scope() as s:
        for f in files:
            doc = yaml.safe_load(f.read_text()) or {}

            for p in doc.get("providers", []):
                if not first_definition(("provider", p["provider_key"]), f):
                    continue

                def _prov(p=p):
                    row = s.scalar(select(ModelProvider).where(ModelProvider.provider_key == p["provider_key"]))
                    if row and not overwrite:
                        return
                    if row is None:
                        row = ModelProvider(provider_key=p["provider_key"])
                        s.add(row)
                    for k, v in p.items():
                        setattr(row, k, v)
                    _audit(s, "model_providers", row, p)
                    counts["providers"] += 1
                guarded(s, _prov)

            for p in doc.get("profiles", []):
                ver = p.get("version", 1)
                if not first_definition(("profile", p["profile_key"], ver), f):
                    continue

                def _prof(p=p, ver=ver):
                    row = s.scalar(select(ProcessingProfile).where(
                        ProcessingProfile.profile_key == p["profile_key"], ProcessingProfile.version == ver))
                    if row and not overwrite:
                        return
                    if row is None:
                        row = ProcessingProfile(profile_key=p["profile_key"], version=ver)
                        s.add(row)
                    row.name, row.domain = p.get("name", p["profile_key"]), p.get("domain")
                    row.settings = p.get("settings", {})
                    _audit(s, "processing_profiles", row, p)
                    counts["profiles"] += 1
                guarded(s, _prof)

            for tax, items in (doc.get("taxonomies") or {}).items():
                for it in items:
                    ver = it.get("version", 1)
                    if not first_definition(("taxonomy", tax, it["key"], ver), f):
                        continue

                    def _tax(tax=tax, it=it, ver=ver):
                        row = s.scalar(select(TaxonomyType).where(TaxonomyType.taxonomy == tax,
                                                                  TaxonomyType.key == it["key"],
                                                                  TaxonomyType.version == ver))
                        if row and not overwrite:
                            return
                        if row is None:
                            row = TaxonomyType(taxonomy=tax, key=it["key"], version=ver)
                            s.add(row)
                        row.label = it.get("label", it["key"])
                        row.parent_key = it.get("parent_key")
                        row.description = it.get("description")
                        row.attributes = {k: v for k, v in it.items()
                                          if k not in ("key", "label", "parent_key", "description", "version")}
                        counts["taxonomies"] += 1
                    guarded(s, _tax)

            for r in doc.get("rulesets", []):
                ver = r.get("version", 1)
                if not first_definition(("ruleset", r["ruleset_key"], ver), f):
                    continue

                def _rs(r=r, ver=ver):
                    row = s.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == r["ruleset_key"],
                                                               ConfigRuleSet.version == ver))
                    if row and not overwrite:
                        return
                    if row is None:
                        row = ConfigRuleSet(ruleset_key=r["ruleset_key"], version=ver)
                        s.add(row)
                    row.description, row.rules = r.get("description"), r.get("rules", [])
                    _audit(s, "config_rulesets", row, r)
                    counts["rulesets"] += 1
                guarded(s, _rs)

            for p in doc.get("prompts", []):
                ver = p.get("version", 1)
                if not first_definition(("prompt", p["prompt_key"], ver), f):
                    continue

                def _pr(p=p, ver=ver):
                    row = s.scalar(select(PromptTemplate).where(PromptTemplate.prompt_key == p["prompt_key"],
                                                                PromptTemplate.version == ver))
                    if row and not overwrite:
                        return
                    if row is None:
                        row = PromptTemplate(prompt_key=p["prompt_key"], version=ver)
                        s.add(row)
                    for k in ("name", "purpose", "stage", "domain", "object_type", "system_prompt",
                              "user_prompt_template", "output_schema", "input_variables", "status"):
                        if k in p:
                            setattr(row, k, p[k])
                    row.name = row.name or p["prompt_key"]
                    _audit(s, "prompt_templates", row, p)
                    counts["prompts"] += 1
                guarded(s, _pr)
    return counts


def _audit(s: Session, table: str, row, after: dict) -> None:
    s.flush()
    s.add(ConfigAudit(table_name=table, row_id=row.id, action="seed", after=json.loads(json.dumps(after, default=str))))
