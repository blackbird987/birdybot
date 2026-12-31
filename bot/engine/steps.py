"""Individual workflow steps (plan, build, review, sensors, verify, commit, done), each one button."""

from __future__ import annotations

import asyncio
import enum
import logging
from typing import Literal

from bot import config
from bot.claude.branch_utils import clear_stale_branches
from bot.claude.types import (
    CODE_CHANGE_TOOLS, Instance, InstanceOrigin,
    InstanceStatus, InstanceType, merge_msg_is_failure,
    merge_msg_release_orphaned, merge_msg_repo_unusable,
)
from bot.engine import ai_project, cut_off, fresh_start, prior_art, sessions as sessions_mod
from bot.platform.base import RequestContext
from bot.platform.formatting import (
    merge_failed_banner,
    merge_failed_button_specs,
)

from bot.engine.chain_git import (
    _find_cut_off_build,
    _find_prior_build_for_chain,
    _find_recoverable_session_predecessor,
    _resolve_chain_repo_path,
)
from bot.engine.step_parse import (
    _extract_latest_plan_text,
    _verify_not_done,
    _verify_outcome,
    _verify_picture,
    _with_plan,
    _verify_why,
)
from bot.claude.sandbox import instance_confined
from bot.engine.step_policy import _load_verify_policy
from bot.engine.step_spawn import (
    SpawnConfig,
    _last_msg_id,
    spawn_from,
)

log = logging.getLogger(__name__)


# --- Individual workflow steps (all return Instance | None) ---

async def on_plan(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    source = ctx.store.get_instance(source_id)
    if not source:
        await ctx.messenger.send_text(ctx.channel_id, "Instance not found.")
        return None
    prompt = config.PLAN_PROMPT_PREFIX + source.prompt
    return await spawn_from(ctx, source_id, SpawnConfig(
        instance_type=InstanceType.QUERY, prompt=prompt,
        mode="explore", origin=InstanceOrigin.PLAN,
        status_text="Planning...", resume_session=True,
    ), source_msg_id=source_msg_id)


def find_cut_off_build(
    ctx: RequestContext, source: Instance | None,
) -> tuple[Instance | None, bool]:
    """The build a restart or a limit stopped, and if its worktree is there to go on in."""
    if source is None:
        return None, False
    return _find_cut_off_build(
        ctx.store, source.session_id, source.repo_path, ctx.runner,
        run_id=ctx.cut_off_id,
    )


async def cut_off_build(ctx: RequestContext, source: Instance | None) -> Instance | None:
    """The build a restart or a limit stopped, for this build to go on in its worktree.

    None means a fresh build. The thread hears it when there was one.
    """
    run, can_go_on = find_cut_off_build(ctx, source)
    if run is None or can_go_on:
        return run
    await cut_off_build_is_gone(ctx, run)
    return None


async def cut_off_build_is_gone(ctx: RequestContext, run: Instance) -> None:
    """Say in the thread that what this build had done is not coming back."""
    log.warning("Cut-off build %s: branch %s or its worktree is gone", run.id, run.branch)
    what = "was stopped by a limit" if not run.cut_off else "a restart cut off"
    cut_off.taken_over(ctx.store, run)
    try:
        await ctx.messenger.send_text(
            ctx.channel_id,
            f"The branch of the build that {what} is gone, "
            "so this build starts fresh from the main branch.",
            silent=True,
        )
    except Exception:
        log.debug("Fresh build notice failed for %s", ctx.channel_id, exc_info=True)


async def on_build(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    source = ctx.store.get_instance(source_id)
    if not source:
        await ctx.messenger.send_text(ctx.channel_id, "Instance not found.")
        return None
    is_plan = source.plan_active
    base_prompt = (
        config.BUILD_FROM_PLAN_PROMPT if is_plan
        else config.BUILD_FROM_QUERY_PROMPT
    )
    # Inject the verbatim plan into the build prompt so a resumed-and-
    # possibly-compacted Claude session implements the actual plan rather
    # than its in-memory recollection. on_build is the manual-button /
    # message-driven path; the autopilot chain runner has its own injection
    # call sites at the single-shot and phase-build branches. See
    # _extract_latest_plan_text for how the plan is recovered when the
    # in-flight chain list is empty (broken-chain recovery).
    prompt = _with_plan(_extract_latest_plan_text(ctx, [], source_id), base_prompt)

    # A build that a restart cut off goes on where it stopped, with what it had
    # not committed yet. Asked before the lookup below, which only knows builds
    # that finished.
    found = await cut_off_build(ctx, source)
    if found:
        log.info("Build %s goes on in %s", found.id, found.worktree_path)
        return await spawn_from(ctx, found.id, SpawnConfig(
            instance_type=InstanceType.TASK, prompt=prompt,
            mode="build", origin=InstanceOrigin.BUILD,
            status_text="Building on...", resume_session=True,
            copy_branch=True, chain_from=found.id, goes_on=True, silent=True,
        ), source_msg_id=source_msg_id)

    # Stack on the prior unmerged build in this thread/session if one exists,
    # so successive Builds extend the same branch instead of re-cutting from
    # master each time. Falls back to a fresh branch when there is no prior,
    # or when the prior was already merged/discarded (branch nulled), or
    # when its worktree is no longer git-registered.
    prior = _find_prior_build_for_chain(
        ctx.store, source.session_id, source.repo_path, runner=ctx.runner,
    )
    if not prior:
        # No live prior found — but maybe one is recoverable (worktree dir
        # survived, only git metadata was lost). Don't silently fall through
        # to fresh-master; that's how the t-3700 bug was invisible.
        recoverable = _find_recoverable_session_predecessor(
            ctx.store, source.session_id, source.repo_path,
        )
        if recoverable:
            await _attempt_inline_worktree_recovery(ctx, recoverable)
            # Re-run the chain lookup — recovery may have made the prior
            # live again. If it did, fall through to the chained spawn.
            prior = _find_prior_build_for_chain(
                ctx.store, source.session_id, source.repo_path,
                runner=ctx.runner,
            )

    if prior:
        log.info(
            "Build chaining: source=%s onto prior=%s (branch=%s, worktree=%s)",
            source.id, prior.id, prior.branch, prior.worktree_path,
        )
        return await spawn_from(ctx, source_id, SpawnConfig(
            instance_type=InstanceType.TASK, prompt=prompt,
            mode="build", origin=InstanceOrigin.BUILD,
            status_text="Building...", resume_session=True,
            copy_branch=True, chain_from=prior.id, silent=True,
        ), source_msg_id=source_msg_id)

    return await spawn_from(ctx, source_id, SpawnConfig(
        instance_type=InstanceType.TASK, prompt=prompt,
        mode="build", origin=InstanceOrigin.BUILD,
        status_text="Building...", resume_session=True,
        auto_branch=True, silent=True,
    ), source_msg_id=source_msg_id)


async def _attempt_inline_worktree_recovery(
    ctx: RequestContext, inst: Instance,
) -> None:
    """Try to re-register a session-mate's lost worktree before fresh-master.

    Three outcomes, all surfaced to the thread (silent fallback was the
    failure mode of t-3700):
      - content matches branch tip → re-registered
        (``ClaudeRunner._reregister_worktree_sync``) →
        thread message ``Recovered prior build {branch}``.
      - content drifted → flag ``manual_recovery_needed=True`` →
        thread message ``Prior build {branch} drifted; starting fresh``.
      - error during check → leave instance alone, log, post a skip notice.

    Mutations to the Instance are persisted via store.update_instance.
    """
    runner = ctx.runner
    if runner is None:
        return
    try:
        decision, reason = await asyncio.to_thread(
            runner._check_worktree_content_matches_branch,
            inst.repo_path, inst.worktree_path, inst.branch,
        )
    except Exception as e:
        log.warning(
            "Inline recovery: divergence check raised for %s",
            inst.branch, exc_info=True,
        )
        try:
            await ctx.messenger.send_text(
                ctx.channel_id,
                f"Couldn't verify prior build `{inst.branch}` "
                f"({e}); starting fresh from master.",
                silent=True,
            )
        except Exception:
            pass
        return

    if decision == "diverged":
        inst.manual_recovery_needed = True
        inst.manual_recovery_reason = reason
        ctx.store.update_instance(inst)
        log.info(
            "Inline recovery: %s drifted from branch tip — manual review (%s)",
            inst.branch, reason,
        )
        try:
            await ctx.messenger.send_text(
                ctx.channel_id,
                f"Prior build `{inst.branch}` lost git metadata AND has "
                f"uncommitted drift ({reason}). Starting this Build fresh "
                f"from master — inspect the prior worktree manually before "
                f"merging anything.",
                silent=True,
            )
        except Exception:
            log.debug("Failed to send drift notice", exc_info=True)
        return

    if decision == "error":
        log.info(
            "Inline recovery: divergence check error for %s: %s",
            inst.branch, reason,
        )
        try:
            await ctx.messenger.send_text(
                ctx.channel_id,
                f"Couldn't verify prior build `{inst.branch}` "
                f"({reason}); starting fresh from master.",
                silent=True,
            )
        except Exception:
            pass
        return

    # decision == "match" → re-register under the per-repo lock.  Same helper
    # as the startup pass: `git worktree add --force` was used here too, and
    # git refuses it for a directory that already exists.
    try:
        repo_lock = runner._get_repo_lock(inst.repo_path)
        async with repo_lock:
            failure = await asyncio.to_thread(
                runner._reregister_worktree_sync,
                inst.repo_path, inst.worktree_path, inst.branch,
            )
    except Exception as e:  # the helper never raises; this is the lock/thread
        log.warning(
            "Inline recovery: re-register raised for %s",
            inst.branch, exc_info=True,
        )
        failure = str(e)

    if failure:
        err = failure[:200]
        log.warning(
            "Inline recovery: re-register failed for %s: %s",
            inst.branch, err,
        )
        try:
            await ctx.messenger.send_text(
                ctx.channel_id,
                f"Couldn't re-register prior build `{inst.branch}` "
                f"({err}); starting fresh from master.",
                silent=True,
            )
        except Exception:
            pass
        return

    log.info("Inline recovery: re-registered worktree for %s", inst.branch)
    try:
        await ctx.messenger.send_text(
            ctx.channel_id,
            f"Recovered prior build `{inst.branch}` (lost git metadata, "
            f"content matched branch tip). Build will chain onto it.",
            silent=True,
        )
    except Exception:
        log.debug("Failed to send recovery notice", exc_info=True)


async def _prior_art_prefix(source: Instance | None) -> str:
    """The git history of what `source`'s plan touches, ready to prepend, or "".

    The reviewer runs behind the read-only floor and cannot run git itself,
    so the bot reads it and hands it over, the same way prior deferred items
    are. A worktree shares the main repo's history, so whichever of the two
    still exists gives the same answer. See bot/engine/prior_art.py.
    """
    if not source:
        return ""
    repo_path = _resolve_chain_repo_path(source)
    plan_text = source.read_result_text()
    if not repo_path or not plan_text:
        return ""
    block = await asyncio.to_thread(prior_art.collect, repo_path, plan_text)
    return f"{block}\n\n" if block else ""


async def on_review_plan(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    prefix = await _prior_art_prefix(ctx.store.get_instance(source_id))
    return await spawn_from(ctx, source_id, SpawnConfig(
        instance_type=InstanceType.QUERY, prompt=prefix + config.PLAN_REVIEW_PROMPT,
        mode="explore", origin=InstanceOrigin.REVIEW_PLAN,
        status_text="Reviewing plan...", resume_session=True,
        # Hard floor: review-plan rewrites plan TEXT only — never source files.
        # Without this, mode="explore" only blocks Edit/Write/NotebookEdit and
        # Bash stays open as a write backdoor (sed/echo>/tee>). See t-3792.
        permission_mode="explore",
    ), source_msg_id=source_msg_id)


async def on_apply_revisions(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    return await spawn_from(ctx, source_id, SpawnConfig(
        instance_type=InstanceType.QUERY, prompt=config.APPLY_REVISIONS_PROMPT,
        mode="explore", origin=InstanceOrigin.APPLY_REVISIONS,
        status_text="Applying revisions...", resume_session=True,
        # Hard floor — see on_review_plan.
        permission_mode="explore",
    ), source_msg_id=source_msg_id)


async def on_tldr(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    """Re-explain the current work or proposal in plain language.

    Resumes the session rather than starting fresh: what it explains is the
    conversation, not the code, and a fresh session would have to re-derive
    the "why" from a diff. It never branches and never copies a branch:
    nothing here writes, so there is nothing to isolate.

    The explore floor is the point, not a precaution: an explanation that
    goes and does more work is not an explanation. `permission_mode="explore"`
    also clamps bash_policy to "none", closing the sed/echo write backdoor
    the same way the plan-review steps do.

    `strip_source_buttons=False` is the one place this differs from every
    other button, and it is the difference between a recap and a workflow
    step. The others advance the work, so clearing the card they were tapped
    on is correct. This one does not: the card it sits on is the one carrying
    Merge, Discard and Done, and asking for a summary must not cost
    the user the buttons they were about to press. Nothing is spawned into
    that card's place, so leaving it intact strands nothing.
    """
    return await spawn_from(ctx, source_id, SpawnConfig(
        instance_type=InstanceType.QUERY, prompt=config.TLDR_PROMPT,
        mode="explore", origin=InstanceOrigin.TLDR,
        status_text="Writing the short version...", resume_session=True,
        permission_mode="explore",
    ), strip_source_buttons=False, source_msg_id=source_msg_id)


async def on_where(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    """Say where the work stands: what is done, what still comes, what waits for
    the owner. The road of ``on_tldr`` in every way, with what the bot knows at
    this moment in the prompt (bot/engine/where.py)."""
    from bot.engine import where  # it asks about chains, which ask about these steps
    source = ctx.store.get_instance(source_id)
    return await spawn_from(ctx, source_id, SpawnConfig(
        instance_type=InstanceType.QUERY,
        prompt=await where.prompt(ctx.store, ctx.runner, ctx.channel_id, source.session_id if source else None),
        mode="explore", origin=InstanceOrigin.WHERE,
        status_text="Looking up where we are...", resume_session=True,
        permission_mode="explore",
    ), strip_source_buttons=False, source_msg_id=source_msg_id)


async def on_fresh_start(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    """Have the session write what a new one needs. The next message in the thread
    starts that one (bot/engine/fresh_start.py). The road of ``on_tldr`` again."""
    source = ctx.store.get_instance(source_id)
    if source:
        reason = await fresh_start.why_not(ctx.store, ctx.runner, ctx.channel_id, source.session_id)
        if reason:
            await ctx.messenger.send_text(ctx.channel_id, f"This conversation can't start fresh now. {reason}")
            return None
    return await spawn_from(ctx, source_id, SpawnConfig(
        instance_type=InstanceType.QUERY, prompt=config.FRESH_SUMMARY_PROMPT,
        mode="explore", origin=InstanceOrigin.FRESH_SUMMARY,
        status_text="Writing the summary...", resume_session=True,
        permission_mode="explore",
    ), strip_source_buttons=False, source_msg_id=source_msg_id)


async def on_review_code(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    """Review code, auto-looping until no issues remain (max 5 rounds)."""
    MAX_ROUNDS = 5
    current_source = source_id
    current_msg = source_msg_id
    result: Instance | None = None

    # LLM-shaped repos get an extra review lens (evals, output validation,
    # derived-data honesty...). Repos that don't call a model see no change at
    # all — no block, no token cost. Resolved once, not per round.
    review_prompt = config.CODE_REVIEW_PROMPT
    src = ctx.store.get_instance(source_id)
    if src and ai_project.is_llm_project(src.repo_path):
        review_prompt += config.AI_PROJECT_REVIEW_LENS

    for round_num in range(MAX_ROUNDS):
        status = "Reviewing code..." if round_num == 0 else f"Re-reviewing (round {round_num + 1})..."
        result = await spawn_from(ctx, current_source, SpawnConfig(
            instance_type=InstanceType.TASK, prompt=review_prompt,
            mode="build", origin=InstanceOrigin.REVIEW_CODE,
            status_text=status, resume_session=True,
            copy_branch=True, silent=True,
        ), source_msg_id=current_msg)

        if not result:
            break

        # Claude paused to ask the user a question. `needs_input` rides on a
        # status=COMPLETED instance (see lifecycle finalize), so without this
        # guard an "asked a question + edited a file" round reads as "changes
        # made, review again": the loop resumes the waiting session and a later
        # clean round overwrites `result`, dropping the question entirely.
        # Return this instance so the chain guard pauses on needs_input.
        # Mirrors the plan-review loop's guard.
        if result.status != InstanceStatus.COMPLETED or result.needs_input:
            break

        # Clean review (no code changes) — done
        if not (CODE_CHANGE_TOOLS & set(result.tools_used or [])):
            break

        # Changes were made — strip buttons from this result, review again
        current_source = result.id
        current_msg = _last_msg_id(result, ctx.platform)

    return result


# --- Sensors ---


async def on_sensors(
    ctx: RequestContext, source_id: str, source_msg_id: str | None = None,
) -> Instance | None:
    """Run deterministic post-build checks; feed failures back to the session.

    All pass/skip → post a compact summary and return the SOURCE instance
    unchanged (the chain's current_id doesn't move). Failures → resume the
    build session with the raw tool output (max_fix_rounds), re-running the
    sensors after each fix turn. Persistent failure halts under the default
    ``block`` policy (via needs_input, same as verify) or warns+advances
    under ``warn`` (.claude/sensors.json). A non-blocking sensor never does any
    of that: its output goes in the notice and the chain moves on.
    """
    from bot.engine.sensors import load_sensor_config, load_test_config, run_sensors

    inst = ctx.store.get_instance(source_id)
    if not inst:
        return None
    cwd = inst.worktree_path or inst.repo_path
    if not cwd:
        return inst  # nothing to sense; chain continues
    # Sensors run with the bot's full environment, on a repo's files and commands.
    if instance_confined(ctx.store, inst):
        try:
            await ctx.messenger.send_text(
                ctx.channel_id,
                "Sensors skipped: this session is sandboxed and they would run outside it.",
                silent=True,
            )
        except Exception:
            log.debug("Sensor notice failed for %s", ctx.channel_id, exc_info=True)
        return inst

    cfg = load_sensor_config(inst.repo_path)
    report = await run_sensors(cwd, inst.repo_path, instance_id=inst.id)

    async def _notify(text: str) -> None:
        try:
            await ctx.messenger.send_text(ctx.channel_id, text, silent=True)
        except Exception:
            log.debug("Sensor notice failed for %s", ctx.channel_id, exc_info=True)

    async def _proof(final: Instance | None) -> str:
        """The proof line for the tree the chain carries on with, or ""."""
        line = await _test_proof_line(inst, final, load_test_config(inst.repo_path) is not None)
        return f"\n{line}" if line else ""

    # No sensors detected/configured at all (docs-only repo, unknown stack):
    # skip truly silently — a "none ran" line on every chain is just noise.
    # The proof line still comes when the branch touched tests.
    if not report.results:
        proof = await _proof(inst)
        if proof:
            await _notify(proof.lstrip("\n"))
        return inst

    if report.passed:
        await _notify(report.notice() + await _proof(inst))
        return inst

    current_source = source_id
    current_msg = source_msg_id
    result: Instance | None = inst
    for round_num in range(cfg["max_fix_rounds"]):
        result = await spawn_from(ctx, current_source, SpawnConfig(
            instance_type=InstanceType.TASK,
            prompt=config.SENSOR_FIX_PROMPT + "\n\n" + report.failure_text(),
            mode="build",
            origin=InstanceOrigin.SENSOR_FIX,
            status_text=(
                "Fixing sensor failures..." if round_num == 0
                else f"Fixing sensor failures (round {round_num + 1})..."
            ),
            resume_session=True,
            copy_branch=True,
            silent=True,
        ), source_msg_id=current_msg)

        if not result:
            return None

        # Paused with a question or died — let the chain guard handle it
        # (mirrors the review/verify loop guards).
        if result.status != InstanceStatus.COMPLETED or result.needs_input:
            return result

        fix_cwd = result.worktree_path or result.repo_path or cwd
        report = await run_sensors(fix_cwd, inst.repo_path, instance_id=result.id)
        if report.passed:
            await _notify(report.notice() + await _proof(result))
            return result

        current_source = result.id
        current_msg = _last_msg_id(result, ctx.platform)

    # Still failing after all fix rounds.
    tail = report.failure_text()
    if len(tail) > 900:
        tail = "…\n" + tail[-900:]
    proof = await _proof(result)
    if cfg["policy"] == "warn":
        await _notify(
            f"{report.summary_line()} — proceeding under warn policy. "
            f"Latest failures:\n{tail}{report.warning_text()}{proof}"
        )
        return result
    # block (default): halt the chain via needs_input, same as verify-fail.
    await _notify(
        f"{report.summary_line()} — halting (sensor failures persist after "
        f"{cfg['max_fix_rounds']} fix rounds):\n{tail}{report.warning_text()}{proof}"
    )
    if result and result.status == InstanceStatus.COMPLETED:
        result.needs_input = True
        ctx.store.update_instance(result)
    return result


async def _test_proof_line(
    inst: Instance, final: Instance | None, suite_configured: bool,
) -> str:
    """Red-before/green-after label for the branch, as one line, or "". Never raises.

    Runs on ``final``'s tree (the instance the chain continues with, after any
    fix rounds) in scratch copies under the data dir, never in the worktree.
    Every run that found a base to compare with is recorded in
    ``data/test_proof.jsonl`` for the escaped-bug report; the line is only
    shown when it says something (``should_show``). Never blocking: it is
    evidence for the reader, not a gate.
    """
    from pathlib import Path

    from bot.engine import test_proof

    target = final or inst
    cwd = target.worktree_path or target.repo_path
    if not cwd:
        return ""
    try:
        wrap = None
        from bot.claude import cgroups

        if await cgroups.ensure_scope_support():
            scope_id = target.id

            def wrap(cmd: list[str]) -> list[str]:
                return cgroups.wrap_command(cmd, scope_id, cgroups.new_scope_unit(scope_id))
        python = test_proof.find_python(
            inst.repo_path, config.install_root(config.CHECKOUT_ROOT),
        )
        res = await asyncio.to_thread(
            test_proof.run_proof, cwd,
            target=getattr(inst, "original_branch", None) or None,
            python=python, wrap=wrap,
            scratch_root=config.DATA_DIR / "proof-scratch",
            budget_s=float(config.TEST_PROOF_BUDGET_SECS),
        )
    except Exception as exc:
        log.warning("Test proof failed for %s", getattr(target, "id", "?"), exc_info=True)
        return f"Proof: could not check ({type(exc).__name__})" if suite_configured else ""
    if res.base_sha:
        test_proof.append_record(config.DATA_DIR / "test_proof.jsonl", res.record(
            instance_id=getattr(target, "id", None), source_id=getattr(inst, "id", None),
            repo=Path(inst.repo_path).name if inst.repo_path else None,
            branch=getattr(target, "branch", None),
        ))
    return res.notice() if test_proof.should_show(res, suite_configured) else ""


async def on_verify(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    """Run verification. Auto-fix loop only on `fail`; other outcomes break.

    Outcomes (`_verify_outcome`):
      pass    — break, chain advances
      skip    — break, chain advances (verify legitimately had nothing to run)
      manual  — verification was impossible ("couldn't verify"). Under `warn`
                or `block_fail`, flag the instance for manual check + advance
                (surfaced in the chain summary). Under `block`, halt with
                needs_input.
      fail    — verify ran and the feature is broken. Re-enter the fix-loop;
                after MAX_FIX_ROUNDS, flag+advance under `warn`, else halt
                (both `block_fail` and `block` halt so a broken feature never
                merges to master).
      crashed — verify environment died (status != COMPLETED). Under `warn` or
                `block_fail`, post a notice in the thread + advance. Under
                `block`, halt.

    Respects verify_policy from .claude/test.json (default: "block_fail").
    """
    MAX_FIX_ROUNDS = 2
    current_source = source_id
    current_msg = source_msg_id
    source_inst = ctx.store.get_instance(source_id)
    verify_policy = _load_verify_policy(
        source_inst, sandboxed=instance_confined(ctx.store, source_inst, ctx=ctx),
    )

    result: Instance | None = None
    for round_num in range(MAX_FIX_ROUNDS + 1):
        status = "Verifying..." if round_num == 0 else f"Re-verifying (fix {round_num})..."
        result = await spawn_from(ctx, current_source, SpawnConfig(
            instance_type=InstanceType.TASK,
            prompt=config.VERIFY_PROMPT,
            mode="build",
            origin=InstanceOrigin.VERIFY,
            status_text=status,
            resume_session=True,
            copy_branch=True,
            silent=True,
        ), source_msg_id=current_msg)

        # A restart cut it off. That says nothing about the feature or about the
        # environment, so it is not an outcome: the caller leaves the step as it is.
        # The same for a usage limit, which would read as a crash here.
        if not result or result.cut_off or result.stopped_by_limit:
            break

        # Claude paused mid-verify to ask a question. `needs_input` rides on a
        # COMPLETED instance, so _verify_outcome would misclassify it as `fail`
        # and burn fix-loop rounds re-running a session that's actually waiting
        # on the user. Return so the chain guard pauses on needs_input instead.
        if result.needs_input:
            break

        outcome = _verify_outcome(result)

        if outcome == "pass":
            # A pass can still say part of the goal was not delivered. It does
            # not change the outcome; the chain lists it when it finishes.
            not_done = _verify_not_done(result)
            if not_done:
                result.verify_not_done = not_done
                ctx.store.update_instance(result)
        if outcome in ("pass", "manual"):
            # For the end card. A check that failed or was skipped has nothing
            # to show.
            (result.verify_picture, result.verify_look_at,
             result.verify_no_picture) = _verify_picture(result)
            ctx.store.update_instance(result)
        if outcome in ("pass", "skip"):
            break

        if outcome == "manual":
            why = _verify_why(result) or "verification couldn't run automatically"
            if verify_policy != "block":
                # warn + block_fail: "couldn't verify" ≠ "verified broken",
                # so flag for manual check and advance rather than hard-stop.
                result.needs_manual_verification = True
                result.manual_verify_reason = why
                ctx.store.update_instance(result)
            else:
                # block: refuse to advance on "I couldn't verify"
                result.needs_input = True
                ctx.store.update_instance(result)
                await ctx.messenger.send_text(
                    ctx.channel_id,
                    f"Verify reported `manual` under block policy — halting. {why}",
                    silent=True,
                )
            break

        if outcome == "crashed":
            why = "verify environment crashed — manual check needed"
            if verify_policy != "block":
                # warn + block_fail: environment death ≠ verified broken.
                # status != COMPLETED so the manual-verify flag can't ride
                # on this instance — a thread notice is the only signal.
                try:
                    await ctx.messenger.send_text(
                        ctx.channel_id,
                        f"Verify environment crashed — proceeding; "
                        f"give this one a manual check. {why}",
                        silent=True,
                    )
                except Exception:
                    log.debug("Crashed-verify notice failed", exc_info=True)
            else:
                # block: halt. The instance already failed so needs_input
                # would not be reached by the chain guard; surface the reason.
                await ctx.messenger.send_text(
                    ctx.channel_id,
                    f"Verify environment crashed under block policy — halting. {why}",
                    silent=True,
                )
            break

        # outcome == "fail" — Claude already tried to fix inline. Decide
        # whether to re-enter the fix-loop or terminate.
        if round_num >= MAX_FIX_ROUNDS:
            if verify_policy == "warn":
                why = (
                    f"verify failed after {MAX_FIX_ROUNDS + 1} rounds — "
                    "manual check needed"
                )
                result.needs_manual_verification = True
                result.manual_verify_reason = why
                ctx.store.update_instance(result)
                await ctx.messenger.send_text(
                    ctx.channel_id,
                    f"Verification failed after {round_num + 1} rounds — "
                    "proceeding; give this one a manual check.",
                    silent=True,
                )
            else:
                # block_fail / block — a broken feature must not merge to
                # master. Halt the chain via needs_input.
                result.needs_input = True
                ctx.store.update_instance(result)
            break

        # Re-enter fix-loop: feed this instance into the next round.
        current_source = result.id
        current_msg = _last_msg_id(result, ctx.platform)

    return result


async def on_commit(ctx: RequestContext, source_id: str, source_msg_id: str | None = None) -> Instance | None:
    return await spawn_from(ctx, source_id, SpawnConfig(
        instance_type=InstanceType.TASK, prompt=config.COMMIT_PROMPT,
        mode="build", origin=InstanceOrigin.COMMIT,
        status_text="Committing...", resume_session=True,
        copy_branch=True, silent=True,
    ), source_msg_id=source_msg_id)


async def on_done(
    ctx: RequestContext,
    source_id: str,
    source_msg_id: str | None = None,
    *,
    prompt_variant: Literal["chain", "standalone"] = "standalone",
    extra_context: str | None = None,
) -> Instance | None:
    """Commit all changes, update changelog, then close the conversation.

    `prompt_variant`:
      - "standalone" (default): full /done — commit + cut release + tag.
      - "chain": commit + update [Unreleased] only. Release/tag run later
        as the autopilot `release` step, after the `verify_release` gate.

    `extra_context` is prepended to the prompt and used by the Amend button
    to surface the verifier's phantom-bullet rationale.
    """
    if prompt_variant == "chain":
        prompt = config.DONE_PROMPT_CHAIN
    else:
        prompt = config.DONE_PROMPT_STANDALONE
    if extra_context:
        prompt = f"{extra_context}\n\n{prompt}"

    cfg = SpawnConfig(
        instance_type=InstanceType.TASK, prompt=prompt,
        mode="build", origin=InstanceOrigin.DONE,
        status_text="Wrapping up...", resume_session=True,
        copy_branch=True, silent=True,
    )
    from bot.engine import recap
    if prompt_variant == "standalone":
        source = ctx.store.get_instance(source_id)
        repo_path_for_lock = source.repo_path if source else None
        # This Done ends in the end card posted below, so its own result
        # card is left out (lifecycle._end_card_follows).
        with recap.card_follows():
            if repo_path_for_lock:
                async with ctx.runner.release_lock_scope(repo_path_for_lock,
                                                         "done-standalone"):
                    result = await spawn_from(ctx, source_id, cfg,
                                              source_msg_id=source_msg_id)
            else:
                result = await spawn_from(ctx, source_id, cfg, source_msg_id=source_msg_id)
    else:
        result = await spawn_from(ctx, source_id, cfg, source_msg_id=source_msg_id)

    if not result or result.status != InstanceStatus.COMPLETED:
        return result

    # In chain mode the `release` step still runs after this — never close
    # the thread mid-chain, even when there is no branch to merge.
    if prompt_variant == "chain":
        return result

    # A Done that asked a question is not finished: no merge, no card, and
    # above all no close on a question nobody has answered yet.
    if result.needs_input:
        return result

    # Standalone Done ends in the end card (bot/engine/recap.py). Its words
    # are gathered now, while the worktree the session runs in still exists.
    draft = await recap.prepare(ctx, result)

    # A build branch gets the same merge + tag sequence the autopilot chain
    # runs. On failure the Merge/Discard buttons remain so the user can
    # resolve by hand. The card decides the close and the ping.
    if result.branch and result.original_branch:
        report: list[str] = []
        outcome = await _finalize_merge(
            ctx, result, skip_close=True, report=report,
        )
        if outcome is MergeOutcome.FAILED:
            await recap.post(ctx, draft, recap.EndState(kind="merge_failed"),
                             close=False)
            # silent=False: this path has no follow-up _exit_chain mention, so
            # the banner post itself must ping or the user never learns the
            # merge failed (the t-4736-class invisible-rot bug).
            await record_merge_failure(
                ctx, result, session_id=result.session_id,
                lead="Done hit a merge conflict, needs your attention.\n\n",
                silent=False,
            )
        elif outcome is MergeOutcome.MERGED:
            await recap.post(ctx, draft, recap.EndState(
                kind="merged", merge_notes=report), close=True)
        else:
            # STOPPED: _finalize_merge posted the warning (it pings) and
            # skipped deploy; the card follows it and the thread stays open.
            await recap.post(ctx, draft, recap.EndState(kind="merge_stopped"),
                             close=False)
        return result

    # No branch to merge: the card, then the close (refused while open).
    await recap.post(ctx, draft, recap.EndState(kind="local"), close=True)
    return result


class MergeOutcome(enum.Enum):
    """How ``_finalize_merge`` ended. Three ways, because two is a lie.

    ``STOPPED`` is the branch landing on a tree that must not ship
    (``merge_blocks_ship``): it merged, so it is not a failure and must not
    reach the merge-failure cleanup and retry path, but nothing after the
    merge ran either, so reporting it as merged logged "complete" for a chain
    that halted before deploy and close.
    """

    MERGED = "merged"
    STOPPED = "stopped"
    FAILED = "failed"


async def _finalize_merge(
    ctx: RequestContext, merge_target: Instance, *, close_silent: bool = False,
    skip_close: bool = False, stop_silent: bool = False,
    report: list[str] | None = None,
) -> MergeOutcome:
    """Merge a build branch + post-merge bookkeeping + close the thread.

    Shared between the autopilot `merge` step and the standalone Done button
    so both call sites apply the same tag/deploy/close sequence.

    Returns MERGED when the whole sequence ran (caller may chain on this),
    STOPPED when the branch landed but the tree must not ship, so deploy and
    close were skipped and the warning was posted here, and FAILED when the
    merge command reported failure. On FAILED, the caller is responsible for
    posting the "use /merge to resolve" hint and surfacing buttons. On
    STOPPED, it owes nothing more than not calling it merged.

    `close_silent`: pass True when the caller already pinged the user (or
    intentionally wants the close to skip the participant mention). The
    autopilot path defaults to a loud close (chain-completion notification);
    the standalone Done path opts in to silent close.

    `skip_close`: merge + bookkeeping + tag, but leave the thread open.
    Fleet ship uses this so the post-deploy verify prompt lands in a live
    thread instead of archiving it only to immediately reopen it.

    `stop_silent`: post the STOPPED warning without a ping. Only for a caller
    that pings about the stop itself (the chain's exit mention), so the user
    is notified once rather than twice for one event.

    `report`: the end card's caller. On MERGED the merge message is appended
    here instead of posted, because the card (bot/engine/recap.py) says it.
    The STOPPED warnings still post: they are what stops the chain.

    The close goes through ``recap.close_thread``, which leaves a thread
    open while its end card has anything open.
    """
    if not merge_target.branch or not merge_target.original_branch:
        return MergeOutcome.FAILED
    merge_msg = await merge_and_record(ctx, merge_target)
    log.info("Auto-merge: %s", merge_msg)
    if merge_msg_is_failure(merge_msg):
        return MergeOutcome.FAILED

    if merge_msg_repo_unusable(merge_msg):
        # The branch landed, but cleanup left conflict markers in tracked
        # files — the repo no longer imports and the bot will not survive a
        # restart. Two things must NOT happen here. Deploying would restart
        # into the broken tree; closing the thread would bury the only
        # notice the user gets, which is exactly how the last occurrence
        # went unseen (the warning posted and the thread archived four
        # seconds later). So: no deploy, no close, and a loud ping.
        log.error("Auto-merge left the repo unusable: %s", merge_msg)
        if ctx.on_merged:
            await ctx.on_merged()
        await ctx.messenger.send_text(
            ctx.channel_id,
            f"⛔ **The merge landed, but the repo is now broken — "
            f"do not restart the bot until it is repaired.**\n{merge_msg}",
            silent=stop_silent,
        )
        return MergeOutcome.STOPPED

    if merge_msg_release_orphaned(merge_msg):
        # The branch landed, but the target it landed on is missing an
        # earlier release. Deploying from here would un-ship that release
        # while the version number climbs, which is precisely the failure
        # nobody notices. So: no deploy, no close, and a loud ping, the
        # same shape as the repo-unusable branch above, for the same reason
        # (a warning posted into a thread that archives seconds later is a
        # warning nobody reads).
        log.error("Auto-merge landed on a tree missing a release: %s", merge_msg)
        if ctx.on_merged:
            await ctx.on_merged()
        await ctx.messenger.send_text(
            ctx.channel_id,
            f"⛔ **The merge landed, but an earlier release is missing from "
            f"it. Do not deploy until it is merged in.**\n{merge_msg}",
            silent=stop_silent,
        )
        return MergeOutcome.STOPPED

    # merge_and_record already did the deploy bookkeeping for a tree that
    # may ship. Apply "merged" tag before close (tag must land before archive)
    if ctx.on_merged:
        await ctx.on_merged()
    if report is not None:
        report.append(merge_msg)
    else:
        await ctx.messenger.send_text(
            ctx.channel_id, f"✅ {merge_msg}",
            silent=True,
        )
    if not skip_close:
        from bot.engine import recap
        await recap.close_thread(
            ctx.store, ctx.messenger, ctx.channel_id, skip_mention=close_silent,
        )
    return MergeOutcome.MERGED


def merge_blocks_ship(msg: str) -> bool:
    """Did the merge land on a tree that must not be shipped or closed on?

    Both markers mean the branch landed (so neither is a merge failure) but
    what it landed on is broken or is missing an earlier release. Every
    merge path stops at the same two things for either: no deploy
    bookkeeping, and no closing the thread on the only notice the user gets.
    """
    return merge_msg_repo_unusable(msg) or merge_msg_release_orphaned(msg)


def _merge_failure_text(
    ctx: RequestContext, inst: Instance, *, for_post: bool = False,
) -> str:
    """The banner for this attempt's failure, after the note on untracked files.

    The note goes first because a reader of the stored text clips it from the
    end. In a post only the note is escaped: the banner's markup is meant.
    """
    banner = merge_failed_banner(ctx.runner._last_merge_failure_kind.get(inst.id))
    note = ctx.runner._last_merge_failure_note.get(inst.id)
    if not note:
        return banner
    return f"{ctx.messenger.escape(note) if for_post else note}\n\n{banner}"


async def merge_and_record(
    ctx: RequestContext, inst: Instance, *, owner_approved: bool = False,
) -> str:
    """Merge a build branch and do the bookkeeping every merge path owes.

    The one sequence behind /merge, the Merge button, both resolver exits and
    ``_finalize_merge``. Five copies of it had drifted: two resolver paths
    cleared stale branch refs by ``inst.branch`` after the merge had already
    set it to None, so they cleared nothing, and only the chain path stopped
    short of deploy bookkeeping on a tree missing a release.

    On failure it refreshes the pending merge's failure kind and text, so what
    a retry leaves behind matches this attempt. On success it drops the pending
    merge, clears the branch from every instance and from history, and
    refreshes deploy state unless ``merge_blocks_ship``. Returns the runner's
    message; tagging, posting and closing stay with the caller.
    """
    branch_name = inst.branch  # Save before the merge clears it
    if not branch_name:
        from bot.store import history as history_mod
        branch_name = history_mod.get_branch_for_instance(inst.id)
    # Only passed when it is True, so a runner double with the old call shape holds.
    approved = {"owner_approved": True} if owner_approved else {}
    msg = await ctx.runner.merge_branch(inst, **approved)
    ctx.store.update_instance(inst)
    if merge_msg_is_failure(msg):
        ctx.store.set_pending_merge_failure_kind(
            inst.id, ctx.runner._last_merge_failure_kind.get(inst.id),
            message=_merge_failure_text(ctx, inst),
        )
        return msg
    ctx.store.clear_pending_merge(inst.id)
    if branch_name:
        clear_stale_branches(ctx.store, branch_name)
    if merge_blocks_ship(msg):
        return msg
    from bot.engine.deploy import apply_post_merge_deploy
    await apply_post_merge_deploy(ctx.messenger, ctx.store, inst)
    return msg


async def merge_from_user(
    ctx: RequestContext, inst: Instance, *, owner_approved: bool = False,
) -> tuple[str, str]:
    """A merge the user asked for: returns ``(card_text, runner_message)``.

    The card text is the runner's message escaped, plus the unescaped
    merge-failed banner when it did not land (its **bold** and `code` are
    intentional). A merge that landed applies the "merged" tag, and one that
    may ship leads with the same check mark ``_finalize_merge`` posts.
    """
    msg = await merge_and_record(ctx, inst, owner_approved=owner_approved)
    text = ctx.messenger.escape(msg)
    if merge_msg_is_failure(msg):
        kind = ctx.runner._last_merge_failure_kind.get(inst.id)
        return f"{text}\n\n{merge_failed_banner(kind)}", msg
    if ctx.on_merged:
        await ctx.on_merged()
    if not merge_blocks_ship(msg):
        text = f"✅ {text}"
    return text, msg


async def record_merge_failure(
    ctx: RequestContext, inst: Instance, *, session_id: str | None,
    channel_id: str | None = None, lead: str = "", silent: bool = True,
) -> None:
    """Post the merge-failed banner and open the pending merge that holds it.

    Every unattended merge ends this way when the branch did not land: the
    chain's merge step, standalone Done, a scheduled auto-merge and fleet
    ship. The pending merge is recorded even if the post fails, because it is
    what keeps Resolve / Retry / Discard reachable and prefixes later
    messages in the thread with the unresolved-merge note.
    """
    channel_id = channel_id or ctx.channel_id
    failure_kind = ctx.runner._last_merge_failure_kind.get(inst.id)
    try:
        await ctx.messenger.send_text(
            channel_id, lead + _merge_failure_text(ctx, inst, for_post=True),
            buttons=merge_failed_button_specs(inst.id), silent=silent,
        )
    except Exception:
        log.debug("Failed to post the merge-failed banner for %s", inst.id, exc_info=True)
    ctx.store.set_pending_merge(
        inst.id, session_id=session_id, channel_id=channel_id,
        repo_name=inst.repo_name, message=_merge_failure_text(ctx, inst),
        failure_kind=failure_kind,
        branch=inst.branch, target=inst.original_branch,
    )
    from bot.engine import waiting
    waiting.notify_changed()


# --- Session resume ---

async def on_sess_resume(
    ctx: RequestContext,
    session_id: str,
    source_msg_id: str | None = None,
) -> None:
    """Resume a desktop CLI session."""
    ctx.store.active_session_id = session_id

    # Strip buttons from session list message
    if source_msg_id:
        try:
            await ctx.messenger.edit_text(ctx.channel_id, source_msg_id, None)
        except Exception:
            pass

    # Load recent messages and show last 2 user+assistant pairs
    fpath = await asyncio.to_thread(sessions_mod.find_session_file, session_id)
    if fpath:
        all_msgs = await asyncio.to_thread(sessions_mod.read_session_messages, fpath, 999)

        pairs = []
        i = len(all_msgs) - 1
        while i >= 0 and len(pairs) < 2:
            if all_msgs[i]["role"] == "assistant":
                assistant_msg = all_msgs[i]
                j = i - 1
                while j >= 0 and all_msgs[j]["role"] != "user":
                    j -= 1
                if j >= 0:
                    pairs.append((all_msgs[j], assistant_msg))
                else:
                    pairs.append((None, assistant_msg))
                i = j - 1
            else:
                i -= 1

        pairs.reverse()

        for user_msg, asst_msg in pairs:
            if user_msg:
                text = user_msg["text"]
                if len(text) > 400:
                    text = text[:400] + "…"
                markup = ctx.messenger.markdown_to_markup(f"**You:**\n{text}")
                try:
                    await ctx.messenger.send_text(ctx.channel_id, markup, silent=True)
                except Exception:
                    await ctx.messenger.send_text(ctx.channel_id, f"You:\n{text[:400]}", silent=True)

            text = asst_msg["text"]
            if len(text) > 400:
                text = text[:400] + "…"
            markup = ctx.messenger.markdown_to_markup(f"**Claude:**\n{text}")
            try:
                await ctx.messenger.send_text(ctx.channel_id, markup, silent=True)
            except Exception:
                await ctx.messenger.send_text(ctx.channel_id, f"Claude:\n{text[:400]}", silent=True)

    await ctx.messenger.send_text(
        ctx.channel_id, "✅ Session resumed. Send a message to continue.", silent=True,
    )
