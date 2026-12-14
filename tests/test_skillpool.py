"""Tests for scripts/skillpool.py, run against a throwaway home folder.

    python tests/test_skillpool.py        (or pytest)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import skillpool as sp  # noqa: E402

scan = sp.scan


def fresh_home() -> Path:
    """Point every path the script uses at an empty temporary home."""
    home = Path(tempfile.mkdtemp(prefix="skillpool-test-"))
    claude = home / ".claude"
    (claude / "skills").mkdir(parents=True)
    for mod in (sp, scan):
        mod.HOME, mod.CLAUDE = home, claude
    sp.SP_HOME = claude / "skillpool"
    for name, sub in (("PROFILES", "profiles"), ("POOL", "pool"), ("SESSIONS", "sessions"), ("EMPTY", "empty"),
                      ("RUN_DIR", "run"), ("BACKUP_DIR", "backups"), ("CONFIG_FILE", "config.json")):
        setattr(sp, name, sp.SP_HOME / sub)
    sp.CACHE_FILE = sp.SP_HOME / "cache" / "listing.json"
    return home


def make_skill(folder: Path, name: str) -> Path:
    d = folder / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: test skill {name}\n---\nbody\n", encoding="utf-8")
    return d


def project(home: Path) -> Path:
    p = home / "work" / "app"
    (p / ".git").mkdir(parents=True)
    return p


def quiet(fn, *args):
    """Run a command function, keeping its console output out of the test log."""
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn(*args)


def test_links_never_touch_their_targets():
    home = fresh_home()
    target = make_skill(home / "elsewhere", "keep")
    link = home / "links" / "keep"
    sp.make_link(link, target)
    assert sp.is_link(link) and (link / "SKILL.md").is_file()
    sp.remove_link(link)
    assert not link.exists() and (target / "SKILL.md").is_file()
    real = home / "links" / "real"
    real.mkdir(parents=True)
    for fn in (lambda: sp.make_link(real, target), lambda: sp.remove_link(real)):
        try:
            fn()
            raise AssertionError("a real folder was replaced or removed")
        except sp.UserError:
            pass
    assert real.is_dir()


def test_new_profile_and_save_rules_need_force():
    home = fresh_home()
    quiet(sp.cmd_new, "docs", "Docs work", None)
    md = sp.PROFILES / "docs" / "CLAUDE.md"
    text = md.read_text(encoding="utf-8")
    assert sp.INDEX_START in text and sp.MEMORY_HEADING in text
    draft = home / "draft.md"
    draft.write_text(text.replace("(這個 profile 的做事方式", "Short sentences. (這個 profile 的做事方式"),
                     encoding="utf-8")
    assert quiet(sp.cmd_save, draft, "docs", False) == 3
    assert "Short sentences" not in md.read_text(encoding="utf-8")
    assert "Short sentences" in (sp.RUN_DIR / "diff-docs-CLAUDE.md.diff").read_text(encoding="utf-8")
    assert quiet(sp.cmd_save, draft, "docs", True) == 0
    saved = md.read_text(encoding="utf-8")
    assert "Short sentences" in saved and saved.count(sp.INDEX_START) == 1
    # a draft without the index block still ends up with one
    draft.write_text("# docs\nonly rules\n", encoding="utf-8")
    quiet(sp.cmd_save, draft, "docs", True)
    assert sp.INDEX_START in md.read_text(encoding="utf-8")
    # profile.json: new is written, a change needs --force
    j = home / "profile-other.json"
    j.write_text(json.dumps({"description": "other"}), encoding="utf-8")
    assert quiet(sp.cmd_save, j, None, False) == 0 and (sp.PROFILES / "other" / "CLAUDE.md").is_file()
    j.write_text(json.dumps({"description": "changed"}), encoding="utf-8")
    assert quiet(sp.cmd_save, j, None, False) == 3
    assert json.loads((sp.PROFILES / "other" / "profile.json").read_text(encoding="utf-8"))["description"] == "other"


def test_pool_skills_are_linked_into_the_profile():
    home = fresh_home()
    make_skill(sp.POOL, "alpha")
    quiet(sp.cmd_new, "docs", "", None)
    own = make_skill(sp.PROFILES / "docs" / ".claude" / "skills", "mine")
    prof = sp.get_profile("docs")
    prof["data"]["skills"] = {"use": ["alpha"]}
    assert sp.sync_skills(prof) == ["linked alpha"]
    assert sp.is_link(sp.profile_skill_dir(prof) / "alpha")
    prof["data"]["skills"] = {"use": []}
    assert sp.sync_skills(prof) == ["unlinked alpha"]
    assert (sp.POOL / "alpha" / "SKILL.md").is_file() and (own / "SKILL.md").is_file()
    assert sp.own_skills(prof) == ["mine"]
    del home


def test_memory_index_lists_projects():
    home = fresh_home()
    quiet(sp.cmd_new, "docs", "", None)
    prof = sp.get_profile("docs")
    proj = project(home)
    sp.note_project(prof, proj)
    key = sp.project_key(proj)
    (prof["dir"] / "memory" / key).mkdir(parents=True)
    (prof["dir"] / "memory" / key / "MEMORY.md").write_text("- a fact\n", encoding="utf-8")
    sp.update_index(prof)
    text = (prof["dir"] / "CLAUDE.md").read_text(encoding="utf-8")
    assert f"memory/{key}/MEMORY.md" in text and str(proj) in text
    sp.update_index(prof)
    assert (prof["dir"] / "CLAUDE.md").read_text(encoding="utf-8") == text
    assert sp.memory_dir(prof, proj) == prof["dir"] / "memory" / key


def test_referenced_skills_only_count_real_references():
    text = ("Use `/deliver` for the pipeline, then /codex-implement.\n"
            "Publish with .agents/skills/wiki-ask/SKILL.md.\n"
            "Plays a loop sound; see https://example.com/loop and src/loop/a.ts and D:/Tool/schedule.\n"
            "Run /unknown-thing.\n")
    known = {"deliver", "codex-implement", "wiki-ask", "loop", "schedule"}
    assert sp.referenced_skills(text, known) == ["codex-implement", "deliver", "wiki-ask"]


def test_project_mcp_only_approved_servers():
    home = fresh_home()
    proj = project(home)
    (proj / ".mcp.json").write_text(json.dumps({"mcpServers": {"a": {"command": "x"}, "b": {"command": "y"}}}),
                                    encoding="utf-8")
    (proj / ".claude").mkdir()
    (proj / ".claude" / "settings.local.json").write_text(json.dumps({"enabledMcpjsonServers": ["a"]}),
                                                         encoding="utf-8")
    names = lambda mode: sorted(n for n, o, _ in sp.raw_mcp_sources(proj, mode) if o == "project")  # noqa: E731
    assert names("approved") == ["a"] and names("all") == ["a", "b"] and names("none") == []


def test_rm_moves_the_folder_and_keeps_pool_skills():
    home = fresh_home()
    make_skill(sp.POOL, "alpha")
    j = home / "docs.json"
    j.write_text(json.dumps({"skills": {"use": ["alpha"]}}), encoding="utf-8")
    quiet(sp.cmd_save, j, None, False)
    assert sp.is_link(sp.PROFILES / "docs" / ".claude" / "skills" / "alpha")
    assert quiet(sp.cmd_rm, "docs", False) == 3 and (sp.PROFILES / "docs").is_dir()
    assert quiet(sp.cmd_rm, "docs", True) == 0
    assert not (sp.PROFILES / "docs").exists()
    assert (sp.POOL / "alpha" / "SKILL.md").is_file()
    assert list((sp.BACKUP_DIR / "profiles").glob("*/docs/profile.json"))


def test_pool_add_and_remove():
    home = fresh_home()
    make_skill(sp.CLAUDE / "skills", "beta")
    assert quiet(sp.cmd_pool, ["add", "beta"], False) == 3 and (sp.CLAUDE / "skills" / "beta").is_dir()
    assert quiet(sp.cmd_pool, ["add", "beta", "--force"], False) == 0
    assert (sp.POOL / "beta" / "SKILL.md").is_file() and not (sp.CLAUDE / "skills" / "beta").exists()
    j = home / "docs.json"
    j.write_text(json.dumps({"skills": {"use": ["beta"]}}), encoding="utf-8")
    quiet(sp.cmd_save, j, None, False)
    assert quiet(sp.cmd_pool, ["remove", "beta", "--force"], False) == 0
    assert (sp.CLAUDE / "skills" / "beta" / "SKILL.md").is_file()
    assert not (sp.PROFILES / "docs" / ".claude" / "skills" / "beta").exists()


def test_session_links_attach_switch_and_sweep():
    home = fresh_home()
    proj = project(home)
    quiet(sp.cmd_new, "docs", "", None)
    quiet(sp.cmd_new, "spine", "", None)
    link = sp.SESSIONS / "m-abc"
    quiet(sp.cmd_session, ["attach", "--link", str(link), "--cwd", str(proj), "docs"])
    assert sp.same_path(sp.link_target(link), sp.PROFILES / "docs")
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        sp.cmd_session(["attach", "--link", str(link), "--cwd", str(proj), "spine", "--context"])
    assert sp.same_path(sp.link_target(link), sp.PROFILES / "spine")
    lines = buf.getvalue().splitlines()
    assert any(line.startswith("memory: ") for line in lines)
    ctx = json.loads(next(line for line in lines if line.startswith("context-json: "))[len("context-json: "):])
    assert ctx["context"].startswith("# SkillPool profile: spine")
    quiet(sp.cmd_session, ["attach", "--link", str(link), "--cwd", str(proj), "--empty"])
    assert sp.same_path(sp.link_target(link), sp.EMPTY)
    try:
        sp.cmd_session(["attach", "--link", str(home / "outside"), "--cwd", str(proj), "docs"])
        raise AssertionError("a link outside the sessions folder was made")
    except sp.UserError:
        pass
    # a mod link whose heartbeat is old goes; the profile it pointed at stays
    quiet(sp.cmd_session, ["attach", "--link", str(link), "--cwd", str(proj), "docs"])
    beat = sp.SESSIONS / "m-abc.alive"
    beat.write_text("x", encoding="utf-8")
    old = time.time() - sp.STALE_SECONDS - 60
    os.utime(beat, (old, old))
    sp.make_link(sp.SESSIONS / "l-999999", sp.PROFILES / "spine")  # a launcher that is gone
    assert sorted(sp.sweep_sessions()) == ["l-999999", "m-abc"]
    assert (sp.PROFILES / "docs" / "CLAUDE.md").is_file() and (sp.PROFILES / "spine" / "CLAUDE.md").is_file()


def test_validate():
    assert sp.validate({"skills": {"use": ["a"], "off": ["b"]}, "mcp": {"only": [], "project": False},
                        "plugins": {"off": ["x"]}}) == []
    assert sp.validate({"skills": {"only": ["a"]}})  # the v0.3 key is gone
    assert sp.validate({"memory": "native"})  # memory is always the profile's


def hook_output(env: dict, event: dict) -> dict | None:
    import contextlib
    import io
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update({k: v for k, v in env.items() if v is not None})
    for k, v in env.items():
        if v is None:
            os.environ.pop(k, None)
    stdin, sys.stdin = sys.stdin, io.StringIO(json.dumps(event))
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            sp.cmd_hook(["session-start"])
    finally:
        sys.stdin = stdin
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    text = buf.getvalue().strip()
    return json.loads(text)["hookSpecificOutput"] if text else None


def test_hook_gives_the_profile_and_this_projects_memory():
    home = fresh_home()
    proj = project(home)
    quiet(sp.cmd_new, "docs", "Docs work", None)
    prof = sp.get_profile("docs")
    mem = sp.memory_dir(prof, proj)
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("- [Codeword](codeword.md) - the codeword is quince\n", encoding="utf-8")
    sp.note_project(prof, proj)
    out = hook_output({"AGENT_PROFILE": "docs", sp.ENV_ADD_DIR_MD: None}, {"cwd": str(proj), "source": "compact"})
    ctx = out["additionalContext"]
    assert out["hookEventName"] == "SessionStart"
    assert "quince" in ctx and "## 規則" in ctx and sp.INDEX_START not in ctx and str(mem).replace("\\", "/") in ctx
    # Claude Code loads the CLAUDE.md itself when the variable is on: only the memory then
    ctx2 = hook_output({"AGENT_PROFILE": "docs", sp.ENV_ADD_DIR_MD: "1"}, {"cwd": str(proj)})["additionalContext"]
    assert "quince" in ctx2 and "## 規則" not in ctx2
    assert hook_output({"AGENT_PROFILE": None}, {"cwd": str(proj)}) is None
    # a long index is cut, with a nudge to tidy it
    (mem / "MEMORY.md").write_text("".join(f"- line {i}\n" for i in range(250)), encoding="utf-8")
    long_ctx = hook_output({"AGENT_PROFILE": "docs"}, {"cwd": str(proj)})["additionalContext"]
    assert "- line 199" in long_ctx and "- line 200" not in long_ctx and "250" in long_ctx
    assert sp.resolve(prof, proj)["settings"]["autoMemoryEnabled"] is False


def test_a_worktree_keeps_its_main_checkouts_memory():
    home = fresh_home()
    main = project(home)
    quiet(sp.cmd_new, "docs", "Docs work", None)
    prof = sp.get_profile("docs")

    def linked(path: Path, gitdir: str) -> Path:
        path.mkdir(parents=True)
        (path / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        return path

    (main / ".git" / "worktrees" / "app-wt").mkdir(parents=True)
    wt = linked(home / "work" / "app-wt", (main / ".git" / "worktrees" / "app-wt").as_posix())
    (wt / "src").mkdir()
    assert sp.worktree_main(wt) == main
    assert sp.memory_dir(prof, wt) == sp.memory_dir(prof, main) == sp.memory_dir(prof, wt / "src")
    assert sp.project_root(wt) == wt  # skills, .mcp.json and the rest still come from the worktree itself
    sp.note_project(prof, wt)
    assert json.loads(sp.projects_file(prof).read_text(encoding="utf-8"))[sp.project_key(main)]["path"] == str(main)

    # a submodule, a bare repository's worktree and one whose main checkout is gone keep their own
    sub = linked(main / "lib", "../.git/modules/lib")
    assert sp.worktree_main(sub) is None and sp.memory_dir(prof, sub) != sp.memory_dir(prof, main)
    (home / "bare.git" / "worktrees" / "x").mkdir(parents=True)
    bare = linked(home / "work" / "bare-wt", (home / "bare.git" / "worktrees" / "x").as_posix())
    gone = linked(home / "work" / "gone-wt", (home / "nowhere" / ".git" / "worktrees" / "y").as_posix())
    assert sp.worktree_main(bare) is None and sp.worktree_main(gone) is None
    assert sp.memory_root(gone) == gone

    mem = sp.memory_dir(prof, main)
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("- [Codeword](codeword.md) - the codeword is quince\n", encoding="utf-8")
    ctx = hook_output({"AGENT_PROFILE": "docs"}, {"cwd": str(wt / "src")})["additionalContext"]
    assert "quince" in ctx and "git worktree" in ctx and wt.as_posix() in ctx
    assert "git worktree" not in hook_output({"AGENT_PROFILE": "docs"}, {"cwd": str(main)})["additionalContext"]


def test_where_names_a_profiles_memory_for_a_folder_without_making_it():
    home = fresh_home()
    app = project(home)
    quiet(sp.cmd_new, "docs", "Docs work", None)
    prof = sp.get_profile("docs")
    code, text = captured(sp.main, ["where", "docs", str(app / "src")])
    assert code == 0
    got = json.loads(text)
    assert got["project_memory"] == str(sp.memory_dir(prof, app))
    assert got["global_memory"] == str(sp.global_memory_dir(prof))
    assert got["claude_md"] == str(prof["dir"] / "CLAUDE.md")
    assert got["folder"] == str(app)
    assert not sp.memory_dir(prof, app).exists()
    try:
        sp.main(["where", "nope", str(app)])
        raise AssertionError("an unknown profile is an error")
    except sp.UserError:
        pass


def test_cross_project_memory_is_an_index_every_project_gets():
    home = fresh_home()
    app = project(home)
    other = home / "work" / "other"
    (other / ".git").mkdir(parents=True)
    quiet(sp.cmd_new, "docs", "Docs work", None)
    prof = sp.get_profile("docs")
    shared = sp.global_memory_dir(prof)
    assert shared.parent == sp.memory_dir(prof, app).parent and shared != sp.memory_dir(prof, app)
    assert not sp.project_key(app).startswith("_")  # no project can land in the shared folder

    ctx = hook_output({"AGENT_PROFILE": "docs"}, {"cwd": str(app)})["additionalContext"]
    assert shared.as_posix() in ctx  # the rules point at it even before it exists
    shared.mkdir(parents=True)
    (shared / "MEMORY.md").write_text("- [Tooling](tooling.md) - the shared codeword is medlar\n", encoding="utf-8")
    (sp.memory_dir(prof, app)).mkdir(parents=True)
    (sp.memory_dir(prof, app) / "MEMORY.md").write_text("- [Codeword](c.md) - the codeword is quince\n",
                                                       encoding="utf-8")
    in_app = hook_output({"AGENT_PROFILE": "docs"}, {"cwd": str(app)})["additionalContext"]
    in_other = hook_output({"AGENT_PROFILE": "docs"}, {"cwd": str(other)})["additionalContext"]
    assert "medlar" in in_app and "quince" in in_app
    assert "medlar" in in_other and "quince" not in in_other
    # cut like a project's index
    (shared / "MEMORY.md").write_text("".join(f"- shared {i}\n" for i in range(250)), encoding="utf-8")
    long_ctx = hook_output({"AGENT_PROFILE": "docs"}, {"cwd": str(other)})["additionalContext"]
    assert "- shared 199" in long_ctx and "- shared 200" not in long_ctx
    # the profile's index and a subagent both name it
    sp.update_index(prof)
    assert f"memory/{sp.GLOBAL_MEMORY}/" in (prof["dir"] / "CLAUDE.md").read_text(encoding="utf-8")
    assert sp.GLOBAL_MEMORY in sp.claude_md_template("x")


def captured(fn, *args) -> tuple[int, str]:
    """Run a command function and return its exit code and console output."""
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        code = fn(*args)
    return code, buf.getvalue()


def test_every_claude_md_keeps_a_memory_section_that_says_where_memory_goes():
    head = sp.MEMORY_HEADING
    # missing: added, with the hint, above the index markers
    text = sp.with_memory_section("# x\n\n## Rules\n\n- be kind\n")
    assert text.index("## Rules") < text.index(head) < text.index(sp.MEMORY_HINT) < text.index(sp.INDEX_START)
    # empty, even when another heading follows: the hint goes in, the next section stays
    text = sp.with_memory_section(f"# x\n\n{head}\n\n## Later\n\nkeep\n")
    assert text.index(head) < text.index(sp.MEMORY_HINT) < text.index("## Later") and "keep" in text
    # with memory in it: left alone, and an index that is there is kept as it is
    kept = f"# x\n\n{head}\n\n- prefers tabs\n\n{sp.INDEX_START}\nrows\n{sp.INDEX_END}\n"
    assert sp.with_memory_section(kept) == kept
    # a profile saved from a draft without the section still gets it
    fresh_home()
    quiet(sp.cmd_new, "docs", "Docs work", None)
    draft = sp.SP_HOME / "draft.md"
    draft.write_text("# docs profile\n\n## Rules\n\n- short answers\n", encoding="utf-8")
    assert quiet(sp.cmd_save, draft, "docs", True) == 0
    md = (sp.PROFILES / "docs" / "CLAUDE.md").read_text(encoding="utf-8")
    assert sp.MEMORY_HINT in md and "short answers" in md and "memory/_global/" in md


def test_the_user_sets_the_default_claude_md_for_new_profiles():
    fresh_home()
    code, text = captured(sp.cmd_template, True)
    info = json.loads(text)
    assert code == 0 and info["custom"] is False and not Path(info["path"]).exists()
    assert Path(info["text"]).read_text(encoding="utf-8") == sp.BUILTIN_TEMPLATE
    draft = sp.SP_HOME / "template-draft.md"
    # refused: a rule below the memory heading would be memory the model may edit
    draft.write_text(f"# {{name}}\n\n{sp.MEMORY_HEADING}\n\n## Shared rule\n", encoding="utf-8")
    try:
        sp.cmd_save_template(draft, False)
        raise AssertionError("a rule below the memory heading was saved")
    except sp.UserError as e:
        assert "Shared rule" in str(e)
    draft.write_text("# {name} profile\n\n{description}\n\n## Rules\n\n## Shared rule\n\n- look it up first\n",
                     encoding="utf-8")
    assert quiet(sp.cmd_save_template, draft, False) == 0
    assert sp.template_sections() == ["## Rules", "## Shared rule"]
    # a new profile starts from it, with its name filled in and the memory section SkillPool needs
    quiet(sp.cmd_new, "docs", "Docs work", None)
    md = (sp.PROFILES / "docs" / "CLAUDE.md").read_text(encoding="utf-8")
    assert md.startswith("# docs profile\n\nDocs work") and "- look it up first" in md
    assert md.index("## Shared rule") < md.index(sp.MEMORY_HEADING) < md.index(sp.MEMORY_HINT)
    assert sp.INDEX_START in md and "memory/_global/" in md
    # a draft that drops a section of the template says so
    plain = sp.SP_HOME / "plain.md"
    plain.write_text("# docs profile\n\n## Rules\n\n- short answers\n", encoding="utf-8")
    code, text = captured(sp.cmd_save, plain, "docs", False)
    assert code == 3 and "## Shared rule" in text
    # changing the template is shown as a diff first; profiles made before keep their CLAUDE.md
    draft.write_text("# {name} profile\n\n## Rules\n\n## Other rule\n", encoding="utf-8")
    assert quiet(sp.cmd_save_template, draft, False) == 3
    assert quiet(sp.cmd_save_template, draft, True) == 0
    assert "## Other rule" in sp.template_file().read_text(encoding="utf-8")
    assert "## Shared rule" in (sp.PROFILES / "docs" / "CLAUDE.md").read_text(encoding="utf-8")
    assert json.loads(captured(sp.cmd_template, True)[1])["custom"] is True


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"pass {name}")
            except Exception as e:  # report every failure, not just the first
                failed += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    sys.exit(1 if failed else 0)
