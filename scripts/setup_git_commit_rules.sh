#!/usr/bin/env bash
# Git 提交规范设置脚本

set -e

# 颜色定义
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

echo -e "${BLUE}🚀 设置 Git 提交规范${NC}"
echo "=" * 60

# 检查是否在git仓库中
if ! git rev-parse --git-dir > /dev/null 2>&1; then
    echo -e "${RED}❌ 当前目录不是 Git 仓库${NC}"
    exit 1
fi

# 1. 设置提交消息模板
echo -e "${YELLOW}📝 设置提交消息模板...${NC}"
if [ -f ".gitmessage" ]; then
    git config commit.template .gitmessage
    echo -e "${GREEN}✅ 提交模板已设置${NC}"
else
    echo -e "${RED}❌ 找不到 .gitmessage 文件${NC}"
fi

# 2. 启用commit-msg hook
echo -e "${YELLOW}🔧 启用提交消息检查hook...${NC}"
if [ -f ".git/hooks/commit-msg" ]; then
    chmod +x .git/hooks/commit-msg
    echo -e "${GREEN}✅ commit-msg hook 已启用${NC}"
else
    echo -e "${RED}❌ 找不到 commit-msg hook 文件${NC}"
fi

# 3. 设置git配置
echo -e "${YELLOW}⚙️  设置Git配置...${NC}"

# 设置提交消息编辑器
git config core.editor "code --wait"

# 设置默认推送行为
git config push.default current

# 设置pull策略
git config pull.rebase false

# 设置行结束符
git config core.autocrlf input

# 设置大小写敏感
git config core.ignorecase false

echo -e "${GREEN}✅ Git配置已设置${NC}"

# 4. 创建提交规范文档
echo -e "${YELLOW}📚 创建提交规范文档...${NC}"
cat > docs/git-commit-rules.md << 'EOF'
# Git 提交规范

## 提交消息格式

```
<type>(<scope>): <subject>

<body>

<footer>
```

### 类型 (type)

- `feat`: 新功能
- `fix`: 修复bug
- `docs`: 文档更新
- `style`: 代码格式调整（不影响代码逻辑）
- `refactor`: 重构代码
- `test`: 测试相关
- `chore`: 构建过程或辅助工具变动
- `perf`: 性能优化

### 范围 (scope)

- `cli`: CLI命令相关
- `agent`: Agent相关
- `gate`: Gate相关
- `tracing`: 追踪功能
- `mermaid`: Mermaid图生成
- `config`: 配置管理
- `test`: 测试相关
- `docs`: 文档相关

### 主体 (body)

- 使用祈使句，现在时态
- 第一行不超过50字符
- 主体部分详细说明修改内容和原因
- 每行不超过72字符

### 示例

```
feat(cli): 新增task report命令的观测性功能

- 集成OpenTelemetry追踪功能
- 实现Mermaid Gate图生成
- 增强报告的可观测性能力

Related: #123
```

```
fix(tracing): 修复OpenTelemetry连接超时问题

- 增加连接超时设置
- 优化错误处理机制
- 添加重试逻辑

Fixes: #456
```

## 使用方式

### 使用模板提交
```bash
git commit -t .gitmessage
```

### 直接提交
```bash
git commit -m "feat(cli): 新增功能"
```

## 注意事项

1. 提交前运行测试确保代码质量
2. 提交消息要清晰描述修改内容
3. 遵循原子提交原则（一个提交一个功能）
4. 及时提交避免大块代码变更
EOF

echo -e "${GREEN}✅ 提交规范文档已创建${NC}"

# 5. 验证设置
echo -e "${YELLOW}🔍 验证设置...${NC}"

# 检查提交模板
echo -e "${BLUE}提交模板:${NC}"
git config --get commit.template

# 检查hook是否启用
echo -e "${BLUE}commit-msg hook:${NC}"
if [ -x ".git/hooks/commit-msg" ]; then
    echo -e "${GREEN}已启用${NC}"
else
    echo -e "${RED}未启用${NC}"
fi

# 显示当前配置
echo -e "${BLUE}当前Git配置:${NC}"
git config --list | grep -E "(core\.editor|push\.default|pull\.rebase)"

echo ""
echo -e "${GREEN}🎉 Git提交规范设置完成！${NC}"
echo ""
echo -e "${YELLOW}📋 下一步:${NC}"
echo "1. 阅读 docs/git-commit-rules.md 了解详细规范"
echo "2. 使用 'git commit -t .gitmessage' 使用模板提交"
echo "3. 遵循原子提交原则，及时提交代码"
echo ""
echo -e "${BLUE}💡 提示:${NC}"
echo "- 提交前确保代码通过测试"
echo "- 提交消息要清晰描述修改内容"
echo "- 及时提交避免大块代码变更"

# 测试提交消息格式
echo ""
echo -e "${YELLOW}🧪 测试提交消息格式...${NC}"
TEST_MSG="feat(test): 测试提交消息格式"
if echo "$TEST_MSG" | grep -qE '^(feat|fix|docs|style|refactor|test|chore|perf)(\(.+\))?: .{1,50}$'; then
    echo -e "${GREEN}✅ 测试消息格式正确${NC}"
else
    echo -e "${RED}❌ 测试消息格式错误${NC}"
fi