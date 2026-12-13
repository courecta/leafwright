import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp import Client, StdioServerParameters  # noqa: E402

from leafwright.agentdocs import AGENTS_MD, SKILL_FRONTMATTER  # noqa: E402
from leafwright.mcp_server import create_server  # noqa: E402

from conftest import write_paper  # noqa: E402

REPO = Path(__file__).resolve().parents[1]

TOOLS = {"init", "ref_search", "ref_add", "ref_list", "ref_remove", "ref_sync", "ref_find", "ref_page", "ref_code", "ref_import",
         "claim_add", "claim_list", "run", "results", "build", "check", "sync_status", "review_comments"}


def call(root, *calls):
    """Run tool calls against an in-process server; return [(is_error, data), ...]."""
    async def go():
        out = []
        async with Client(create_server(root)) as c:
            for name, args in calls:
                r = await c.call_tool(name, args)
                texts = [b.text for b in r.content if getattr(b, "type", "") == "text"]
                data = r.structured_content
                if isinstance(data, dict) and set(data) == {"result"}:
                    data = data["result"]
                if data is None and texts and not r.is_error:
                    try:
                        data = json.loads(texts[0])
                    except json.JSONDecodeError:
                        data = texts[0]
                out.append((r.is_error, data if not r.is_error else " ".join(texts), r.content))
        return out
    return asyncio.run(go())


def test_tools_are_listed(project):
    async def go():
        async with Client(create_server(project.root)) as c:
            return {t.name for t in (await c.list_tools()).tools}
    assert asyncio.run(go()) == TOOLS


def test_errors_reach_the_model_with_their_message(tmp_path):
    ((err, msg, _),) = call(tmp_path, ("check", {}))
    assert err and "leafwright init" in msg and "init tool" in msg


def test_init_sets_up_the_project_for_agents(tmp_path):
    ((err, data, _),) = call(tmp_path, ("init", {}))
    assert not err and "AGENTS.md" in data["created"] and ".mcp.json" in data["created"]
    assert (tmp_path / "CLAUDE.md").read_text() == "@AGENTS.md\n"
    server = json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]["leafwright"]
    # `leafwright mcp` when it's on PATH, else this Python with -m (a venv install).
    assert server["args"][-1] == "mcp" and (server["command"] == "leafwright" or Path(server["command"]).exists())


def test_find_page_claim_check_loop(project, store):
    write_paper(project, "We use 4000 warmup steps~\\cite[p.~7]{vaswani2017attention}. % claim: warmup")
    find, page, bad, good, chk = call(
        project.root,
        ("ref_find", {"text": "warmup_steps = 4000"}),
        ("ref_page", {"key": "vaswani2017attention", "page": 7}),
        ("claim_add", {"id": "warmup", "key": "vaswani2017attention", "page": 7, "quote": "warmup_steps = 8000"}),
        ("claim_add", {"id": "warmup", "key": "vaswani2017attention", "page": 7, "quote": "warmup_steps = 4000"}),
        ("check", {}),
    )
    assert find[1][0]["page"] == 7
    assert not page[0] and "5.3 Optimizer" in page[2][0].text
    # The fake PDF can't be rendered, so the tool says where the page is instead.
    assert "no page image" in page[2][1].text
    assert bad[0] and "a number in the quote is not" in bad[1]
    assert not good[0] and good[1]["latex"].endswith("% claim: warmup")
    assert chk[1]["ok"] is True, chk[1]


def test_claim_add_cannot_be_forced_over_mcp(project):
    async def go():
        async with Client(create_server(project.root)) as c:
            tool = next(t for t in (await c.list_tools()).tools if t.name == "claim_add")
            return tool.input_schema["properties"]
    assert "force" not in asyncio.run(go())


TRAIN = "from leafwright import log_metric\nlog_metric('acc', 91.234, fmt='{:.1f}')\nprint('done')\n"


def test_run_tool_and_result_claim(project, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(REPO / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""))
    (project.root / "code" / "train.py").write_text(TRAIN)
    write_paper(project, "We reach \\result{base}{acc}\\%. % claim: our-acc")
    run, claim, chk = call(
        project.root,
        ("run", {"command": [sys.executable, "code/train.py"], "name": "base"}),
        ("claim_add", {"id": "our-acc", "run": "base", "metric": "acc"}),
        ("check", {}),
    )
    assert not run[0] and run[1]["metrics"] == {"acc": "91.2"} and run[1]["latex"]["acc"] == "\\result{base}{acc}"
    assert "done" in run[1]["log_tail"]
    assert not claim[0] and claim[1]["value"] == "91.2"
    assert chk[1]["ok"] is True, chk[1]


def test_run_tool_times_out(project):
    ((err, data, _),) = call(project.root, ("run", {"command": [sys.executable, "-c", "import time; time.sleep(30)"],
                                                    "name": "slow", "timeout_s": 1}))
    assert not err and data["timed_out"] is True and data["exit_code"] != 0


def test_stdio_server_keeps_stdout_clean(project):
    """Over real stdio, any stray print would corrupt the protocol."""
    params = StdioServerParameters(command=sys.executable, args=["-m", "leafwright", "mcp", "--project", str(project.root)],
                                   env={**os.environ, "PYTHONPATH": str(REPO / "src")})

    async def go():
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            r = await c.call_tool("check", {})
            return names, r.is_error
    names, is_error = asyncio.run(go())
    assert names == TOOLS and not is_error


def test_skill_md_matches_agents_md():
    assert (REPO / "skills" / "leafwright" / "SKILL.md").read_text() == SKILL_FRONTMATTER + AGENTS_MD


def test_ref_page_zooms_into_a_region(project, store):
    """A region comes back as a sharper image of part of the page, without the page text."""
    pymupdf = pytest.importorskip("pymupdf")
    import struct

    doc = pymupdf.open()
    for i in range(8):
        doc.new_page().insert_text((72, 72), f"page {i + 1}")
    store.pdf_path("vaswani2017attention").write_bytes(doc.tobytes())

    def size(block):
        import base64
        raw = base64.b64decode(block.data)
        return struct.unpack(">II", raw[16:24])

    full, zoomed, bad = call(project.root,
                             ("ref_page", {"key": "vaswani2017attention", "page": 7}),
                             ("ref_page", {"key": "vaswani2017attention", "page": 7, "region": "top-right"}),
                             ("ref_page", {"key": "vaswani2017attention", "page": 7, "region": "sideways"}))
    (fw, fh), (zw, zh) = size(full[2][1]), size(zoomed[2][1])
    assert "text" in full[1] and zoomed[1] == {"key": "vaswani2017attention", "page": 7,
                                                "pdf": "refs/vaswani2017attention.pdf", "pdf_page": 7,
                                                "region": "top-right"}
    # The top-right quarter (55% of each side) is rendered with its long side ~1400 px,
    # about twice the full page's resolution.
    assert max(zw, zh) == pytest.approx(1400, abs=10)
    assert zw / (0.55 * fw) > 1.9
    assert bad[0] and "x0,y0,x1,y1" in bad[1]
