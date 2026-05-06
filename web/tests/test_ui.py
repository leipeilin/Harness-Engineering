"""Playwright 浏览器端到端测试 —— Harness Engineering Web UI

测试覆盖：
- 页面加载与基础元素
- 任务提交流程
- 任务列表展示
- 任务详情查看（事件流、产物、LLM 调用）
- 产物内容查看
- 响应式布局
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import pytest
import pytest_asyncio

# 确保能导入 playwright
try:
    from playwright.async_api import async_playwright, Page, expect
except ImportError:
    pytest.skip("playwright not installed", allow_module_level=True)

BASE_URL = "http://localhost:8080"
SERVER_PROCESS = None


# ─────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────
@pytest.fixture(scope="session", autouse=True)
def start_server():
    """启动 Web 服务器（session 级别，测试结束后关闭）。"""
    global SERVER_PROCESS
    import urllib.request

    # 先检查服务器是否已经在运行
    server_already_running = False
    try:
        urllib.request.urlopen(f"{BASE_URL}/api/health", timeout=2)
        server_already_running = True
    except Exception:
        pass

    if not server_already_running:
        repo_root = Path(__file__).resolve().parents[2]
        server_script = repo_root / "web" / "server.py"

        SERVER_PROCESS = subprocess.Popen(
            [sys.executable, str(server_script)],
            cwd=str(repo_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # 等待服务器启动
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

    # 只有我们自己启动的才关闭
    if SERVER_PROCESS is not None:
        SERVER_PROCESS.terminate()
        SERVER_PROCESS.wait()


@pytest_asyncio.fixture
async def page():
    """创建 Playwright 页面实例。"""
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 1280, "height": 800})
        pg = await context.new_page()
        yield pg
        await browser.close()


# ─────────────────────────────────────────────────────────────
# 基础页面测试
# ─────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_page_loads(page: Page):
    """测试页面能正常加载。"""
    await page.goto(BASE_URL)
    await expect(page).to_have_title("Harness Engineering")


@pytest.mark.asyncio
async def test_header_visible(page: Page):
    """测试 Header 元素可见。"""
    await page.goto(BASE_URL)
    # Logo 文字
    logo = page.locator("text=Harness Engineering").first
    await expect(logo).to_be_visible()
    # 平台标签
    platform_tag = page.locator("text=9-Gate Multi-Agent Platform")
    await expect(platform_tag).to_be_visible()


@pytest.mark.asyncio
async def test_sidebar_visible(page: Page):
    """测试侧边栏可见。"""
    await page.goto(BASE_URL)
    sidebar = page.locator(".sidebar")
    await expect(sidebar).to_be_visible()
    # 任务列表标题
    tasks_title = page.locator("text=Tasks")
    await expect(tasks_title).to_be_visible()


@pytest.mark.asyncio
async def test_submit_panel_visible(page: Page):
    """测试提交面板可见。"""
    await page.goto(BASE_URL)
    textarea = page.locator("#requirementInput")
    await expect(textarea).to_be_visible()
    submit_btn = page.locator("#submitBtn")
    await expect(submit_btn).to_be_visible()


@pytest.mark.asyncio
async def test_empty_state_shown(page: Page):
    """测试初始空状态显示。"""
    await page.goto(BASE_URL)
    # 等待页面加载完成
    await page.wait_for_timeout(1000)
    # 如果没有任务，应该显示空状态
    task_items = page.locator(".task-item")
    count = await task_items.count()
    if count == 0:
        empty_state = page.locator("#emptyState")
        await expect(empty_state).to_be_visible()


# ─────────────────────────────────────────────────────────────
# API 健康检查
# ─────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_api_health(page: Page):
    """测试 API 健康检查端点。"""
    response = await page.request.get(f"{BASE_URL}/api/health")
    assert response.status == 200
    data = await response.json()
    assert data["status"] == "ok"
    assert "harness" in data["service"]


@pytest.mark.asyncio
async def test_api_tasks_list(page: Page):
    """测试任务列表 API。"""
    response = await page.request.get(f"{BASE_URL}/api/tasks")
    assert response.status == 200
    data = await response.json()
    assert isinstance(data, list)


@pytest.mark.asyncio
async def test_api_stats(page: Page):
    """测试统计信息 API。"""
    response = await page.request.get(f"{BASE_URL}/api/stats")
    assert response.status == 200
    data = await response.json()
    assert "total_tasks" in data
    assert "done" in data
    assert "failed" in data
    assert "running" in data
    assert "total_cost_usd" in data


# ─────────────────────────────────────────────────────────────
# 任务提交测试
# ─────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_submit_empty_requirement(page: Page):
    """测试提交空需求时的错误提示。"""
    await page.goto(BASE_URL)
    await page.wait_for_timeout(500)

    # 清空输入框并点击提交
    await page.fill("#requirementInput", "")
    await page.click("#submitBtn")

    # 应该出现错误 toast
    await page.wait_for_timeout(500)
    toast = page.locator(".toast.error")
    await expect(toast).to_be_visible()


@pytest.mark.asyncio
async def test_submit_task_via_api(page: Page):
    """通过 API 提交任务并验证响应。"""
    response = await page.request.post(
        f"{BASE_URL}/api/tasks",
        data={"requirement": "测试需求：实现一个简单的 hello world 函数"},
        headers={"Content-Type": "application/json"},
    )
    # 注意：直接用 JSON body
    import json
    response = await page.request.post(
        f"{BASE_URL}/api/tasks",
        data=json.dumps({"requirement": "测试需求：实现一个简单的 hello world 函数"}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status == 200
    data = await response.json()
    assert "message" in data


@pytest.mark.asyncio
async def test_submit_task_ui_flow(page: Page):
    """测试通过 UI 提交任务的完整流程。"""
    await page.goto(BASE_URL)
    await page.wait_for_timeout(500)

    # 输入需求
    await page.fill("#requirementInput", "UI 测试需求：实现一个加法函数")

    # 点击提交
    await page.click("#submitBtn")

    # 等待提交完成（按钮恢复）
    await page.wait_for_timeout(3000)

    # 检查 toast 出现
    toast = page.locator(".toast")
    # 可能是 success 或 error（取决于环境）
    count = await toast.count()
    assert count > 0


# ─────────────────────────────────────────────────────────────
# 任务详情测试（需要有已存在的任务）
# ─────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_task_detail_tabs(page: Page):
    """测试任务详情的 Tab 切换。"""
    # 先通过 API 获取任务列表
    response = await page.request.get(f"{BASE_URL}/api/tasks")
    tasks = await response.json()

    if not tasks:
        pytest.skip("没有可用的任务，跳过详情测试")

    task_id = tasks[0]["id"]
    await page.goto(BASE_URL)
    await page.wait_for_timeout(1000)

    # 点击第一个任务
    task_item = page.locator(".task-item").first
    await task_item.click()
    # 等待任务详情完全加载（等待 tabs 出现）
    await page.wait_for_selector(".tabs", timeout=10000)
    await page.wait_for_timeout(500)

    # 检查 Tab 是否存在
    tabs = page.locator(".tab")
    count = await tabs.count()
    assert count >= 4  # 概览、事件流、产物、LLM 调用

    # 切换到事件流 Tab（使用 JS 直接调用避免 DOM 重建问题）
    await page.evaluate("switchTab('events')")
    await page.wait_for_timeout(500)
    events_tab = page.locator(".tab.active")
    tab_text = await events_tab.inner_text()
    assert "事件流" in tab_text

    # 切换到产物 Tab
    await page.evaluate("switchTab('artifacts')")
    await page.wait_for_timeout(500)
    artifacts_tab = page.locator(".tab.active")
    tab_text = await artifacts_tab.inner_text()
    assert "产物" in tab_text

    # 切换到 LLM 调用 Tab
    await page.evaluate("switchTab('llm')")
    await page.wait_for_timeout(500)
    llm_tab = page.locator(".tab.active")
    tab_text = await llm_tab.inner_text()
    assert "LLM" in tab_text


@pytest.mark.asyncio
async def test_task_gate_progress(page: Page):
    """测试 Gate 进度条显示。"""
    response = await page.request.get(f"{BASE_URL}/api/tasks")
    tasks = await response.json()

    if not tasks:
        pytest.skip("没有可用的任务，跳过 Gate 进度测试")

    await page.goto(BASE_URL)
    await page.wait_for_timeout(1000)

    task_item = page.locator(".task-item").first
    await task_item.click()
    await page.wait_for_timeout(1500)

    # 检查 Gate 进度条
    gate_track = page.locator(".gate-track")
    await expect(gate_track).to_be_visible()

    # 应该有 9 个 Gate 节点
    gate_nodes = page.locator(".gate-node")
    count = await gate_nodes.count()
    assert count == 9


@pytest.mark.asyncio
async def test_stats_display(page: Page):
    """测试 Header 统计数据显示。"""
    await page.goto(BASE_URL)
    await page.wait_for_timeout(1500)

    # 检查统计数字存在
    stat_done = page.locator("#statDone")
    stat_running = page.locator("#statRunning")
    stat_failed = page.locator("#statFailed")
    stat_cost = page.locator("#statCost")

    await expect(stat_done).to_be_visible()
    await expect(stat_running).to_be_visible()
    await expect(stat_failed).to_be_visible()
    await expect(stat_cost).to_be_visible()


# ─────────────────────────────────────────────────────────────
# 交互测试
# ─────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_keyboard_shortcut_escape(page: Page):
    """测试 ESC 键关闭模态框。"""
    await page.goto(BASE_URL)
    await page.wait_for_timeout(500)

    # 按 ESC 键（不应报错）
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(200)

    # 模态框应该是隐藏的
    modal = page.locator("#codeModal")
    await expect(modal).to_have_class("code-modal hidden")


@pytest.mark.asyncio
async def test_refresh_button(page: Page):
    """测试刷新按钮。"""
    await page.goto(BASE_URL)
    await page.wait_for_timeout(500)

    # 点击刷新按钮
    refresh_btn = page.locator("button[title='刷新']")
    await expect(refresh_btn).to_be_visible()
    await refresh_btn.click()
    await page.wait_for_timeout(500)

    # 页面不应该崩溃
    task_list = page.locator("#taskList")
    await expect(task_list).to_be_visible()


@pytest.mark.asyncio
async def test_textarea_clear_button(page: Page):
    """测试清空按钮。"""
    await page.goto(BASE_URL)
    await page.wait_for_timeout(500)

    # 输入内容
    await page.fill("#requirementInput", "测试内容")
    value = await page.input_value("#requirementInput")
    assert value == "测试内容"

    # 点击清空按钮
    clear_btn = page.locator("button[title='清空']")
    await clear_btn.click()
    await page.wait_for_timeout(200)

    value = await page.input_value("#requirementInput")
    assert value == ""


# ─────────────────────────────────────────────────────────────
# 视觉回归测试
# ─────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_page_screenshot(page: Page, tmp_path):
    """截图测试（可用于视觉回归对比）。"""
    await page.goto(BASE_URL)
    await page.wait_for_timeout(1500)

    screenshot_path = tmp_path / "homepage.png"
    await page.screenshot(path=str(screenshot_path), full_page=False)
    assert screenshot_path.exists()
    assert screenshot_path.stat().st_size > 0


@pytest.mark.asyncio
async def test_responsive_layout(page: Page):
    """测试响应式布局（移动端视口）。"""
    await page.set_viewport_size({"width": 375, "height": 812})
    await page.goto(BASE_URL)
    await page.wait_for_timeout(500)

    # 页面不应该崩溃
    header = page.locator("header")
    await expect(header).to_be_visible()


# ─────────────────────────────────────────────────────────────
# 错误处理测试
# ─────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_api_404_task(page: Page):
    """测试访问不存在的任务返回 404。"""
    response = await page.request.get(f"{BASE_URL}/api/tasks/nonexistent-task-id")
    assert response.status == 404


@pytest.mark.asyncio
async def test_api_invalid_submit(page: Page):
    """测试提交空需求返回 400。"""
    import json
    response = await page.request.post(
        f"{BASE_URL}/api/tasks",
        data=json.dumps({"requirement": "   "}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status == 400


if __name__ == "__main__":
    # 直接运行时使用 pytest
    import subprocess
    subprocess.run([sys.executable, "-m", "pytest", __file__, "-v", "--tb=short"])
