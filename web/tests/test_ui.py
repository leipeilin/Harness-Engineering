"""Playwright 浏览器端到端测试 —— Harness Engineering Web UI（重写版）

本测试套件适配 Vue3 + Vite 重写后的前端，所有断言基于 `data-testid` 选择器，
而非旧版的 css 类名/id。如需运行：

  make web-build   # 先构建前端产物到 web/static/
  make web-test
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
import pytest_asyncio

try:
    from playwright.async_api import Page, async_playwright, expect
except ImportError:  # pragma: no cover
    pytest.skip("playwright not installed", allow_module_level=True)

BASE_URL = "http://localhost:8080"
SERVER_PROCESS = None


# ─────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────
@pytest.fixture(scope="session", autouse=True)
def start_server():
    """启动 Web 服务器（session 级别）。"""
    global SERVER_PROCESS
    import urllib.request

    # 先检查是否已运行
    server_already_running = False
    try:
        urllib.request.urlopen(f"{BASE_URL}/api/health", timeout=2)
        server_already_running = True
    except Exception:
        pass

    if not server_already_running:
        repo_root = Path(__file__).resolve().parents[2]
        # 校验前端产物存在
        index_html = repo_root / "web" / "static" / "index.html"
        if not index_html.exists():
            pytest.skip(
                "前端产物 web/static/index.html 不存在，请先执行 `make web-build`",
                allow_module_level=False,
            )

        server_script = repo_root / "web" / "server.py"
        SERVER_PROCESS = subprocess.Popen(
            [sys.executable, str(server_script)],
            cwd=str(repo_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        for _ in range(30):
            try:
                urllib.request.urlopen(f"{BASE_URL}/api/health", timeout=1)
                break
            except Exception:
                time.sleep(0.5)
        else:
            SERVER_PROCESS.terminate()
            pytest.fail("Web 服务器启动超时")

    yield

    if SERVER_PROCESS is not None:
        SERVER_PROCESS.terminate()
        SERVER_PROCESS.wait()


@pytest_asyncio.fixture
async def page():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 1440, "height": 900})
        pg = await context.new_page()
        yield pg
        await browser.close()


# ─────────────────────────────────────────────
# 基础页面
# ─────────────────────────────────────────────
@pytest.mark.asyncio
async def test_page_loads(page: Page):
    await page.goto(BASE_URL)
    await expect(page).to_have_title("Harness Engineering")


@pytest.mark.asyncio
async def test_app_header_visible(page: Page):
    await page.goto(BASE_URL)
    header = page.locator('[data-testid="app-header"]')
    await expect(header).to_be_visible()
    await expect(page.locator("text=Harness Engineering")).to_be_visible()


@pytest.mark.asyncio
async def test_three_pane_layout(page: Page):
    """主页面应呈现：Gate 时间线 + 对话流 + 历史任务侧栏 三栏布局。"""
    await page.goto(BASE_URL)
    await expect(page.locator('[data-testid="gate-timeline"]')).to_be_visible()
    await expect(page.locator('[data-testid="chat-stream"]')).to_be_visible()
    await expect(page.locator('[data-testid="task-sidebar"]')).to_be_visible()
    await expect(page.locator('[data-testid="composer-input"]')).to_be_visible()


@pytest.mark.asyncio
async def test_gate_timeline_has_9_nodes(page: Page):
    await page.goto(BASE_URL)
    nodes = page.locator('[data-testid^="gate-node-G"]')
    await expect(nodes).to_have_count(9)


@pytest.mark.asyncio
async def test_stats_chips_visible(page: Page):
    await page.goto(BASE_URL)
    for tid in ("stat-done", "stat-running", "stat-failed", "stat-cost"):
        await expect(page.locator(f'[data-testid="{tid}"]')).to_be_visible()


# ─────────────────────────────────────────────
# API 健康检查
# ─────────────────────────────────────────────
@pytest.mark.asyncio
async def test_api_health(page: Page):
    response = await page.request.get(f"{BASE_URL}/api/health")
    assert response.status == 200
    data = await response.json()
    assert data["status"] == "ok"
    assert "harness" in data["service"]


@pytest.mark.asyncio
async def test_api_tasks_list(page: Page):
    response = await page.request.get(f"{BASE_URL}/api/tasks")
    assert response.status == 200
    assert isinstance(await response.json(), list)


@pytest.mark.asyncio
async def test_api_stats(page: Page):
    response = await page.request.get(f"{BASE_URL}/api/stats")
    assert response.status == 200
    data = await response.json()
    assert all(k in data for k in ("total_tasks", "done", "failed", "running", "total_cost_usd"))


# ─────────────────────────────────────────────
# Composer 行为
# ─────────────────────────────────────────────
@pytest.mark.asyncio
async def test_composer_submit_disabled_when_empty(page: Page):
    await page.goto(BASE_URL)
    btn = page.locator('[data-testid="composer-submit"]')
    await expect(btn).to_be_disabled()


@pytest.mark.asyncio
async def test_composer_submit_enabled_after_input(page: Page):
    await page.goto(BASE_URL)
    await page.fill('[data-testid="composer-input"]', "测试需求")
    btn = page.locator('[data-testid="composer-submit"]')
    await expect(btn).to_be_enabled()


@pytest.mark.asyncio
async def test_submit_task_via_api(page: Page):
    response = await page.request.post(
        f"{BASE_URL}/api/tasks",
        data=json.dumps({"requirement": "测试需求：实现一个简单的 hello world 函数"}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status == 200
    data = await response.json()
    assert "task_id" in data


@pytest.mark.asyncio
async def test_api_invalid_submit(page: Page):
    response = await page.request.post(
        f"{BASE_URL}/api/tasks",
        data=json.dumps({"requirement": "   "}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status == 400


# ─────────────────────────────────────────────
# 选中已有任务
# ─────────────────────────────────────────────
@pytest.mark.asyncio
async def test_select_task_from_sidebar(page: Page):
    response = await page.request.get(f"{BASE_URL}/api/tasks")
    tasks = await response.json()
    if not tasks:
        pytest.skip("当前没有可用任务，跳过")

    await page.goto(BASE_URL)
    await page.wait_for_timeout(800)

    first = page.locator('[data-testid^="task-item-"]').first
    await expect(first).to_be_visible()
    await first.click()
    await page.wait_for_timeout(800)

    # 对话流应渲染消息
    chat = page.locator('[data-testid="chat-stream"]')
    await expect(chat).to_be_visible()


# ─────────────────────────────────────────────
# 错误处理
# ─────────────────────────────────────────────
@pytest.mark.asyncio
async def test_api_404_task(page: Page):
    response = await page.request.get(f"{BASE_URL}/api/tasks/nonexistent-task-id")
    assert response.status == 404


# ─────────────────────────────────────────────
# 响应式 / 视觉
# ─────────────────────────────────────────────
@pytest.mark.asyncio
async def test_responsive_layout(page: Page):
    await page.set_viewport_size({"width": 768, "height": 900})
    await page.goto(BASE_URL)
    await page.wait_for_timeout(500)
    # 输入框依旧可见
    await expect(page.locator('[data-testid="composer-input"]')).to_be_visible()


@pytest.mark.asyncio
async def test_page_screenshot(page: Page, tmp_path):
    await page.goto(BASE_URL)
    await page.wait_for_timeout(800)
    p = tmp_path / "homepage.png"
    await page.screenshot(path=str(p), full_page=False)
    assert p.exists() and p.stat().st_size > 0


if __name__ == "__main__":
    subprocess.run([sys.executable, "-m", "pytest", __file__, "-v", "--tb=short"])
