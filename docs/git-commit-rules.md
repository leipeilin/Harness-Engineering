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
