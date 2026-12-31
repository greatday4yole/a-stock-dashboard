# A 股持仓行情 · 公开静态网页版

把本地 `LDLChinaStock-V1.1/dashboard` 的完整主页发布到 GitHub Pages，由 GitHub
Actions 在 A 股交易时段定时抓取行情与衍生指标，生成公开明文快照。部署后不依赖任何
本地机器是否开机，手机、平板、电脑都可以通过外网访问。

- 站点：<https://greatday4yole.github.io/a-stock-dashboard/>
- 访问方式：**无需密码或访问 key，打开页面即可查看完整看板**
- 数据：定时刷新，只读；网页端不支持修改组合、回填盘中数据或作废模拟盘记录

> **公开范围提醒**：本站点及其 `static-api/*.json` 全部公开，包括股票列表、
> 持仓数量、成本、现金、负债、当前与历史盈亏、模拟交易和自动领航记录。
> 任何能够访问站点或仓库 Pages 产物的人都可以读取这些数据，请勿再将其视为私有看板。

## 工作方式

1. GitHub Actions 每 5 分钟运行一次（中国时间 09:00–15:59，工作日），每小时
   做一次完整刷新，收盘后补一次收盘快照。
2. Runner 用仓库 Secret `SOURCE_DATA_KEY` 解密 `bundle/source-data.tar.gz.enc`，
   得到 `config/`、`data/` 和个人指数快照。该密钥只用于 CI 解密，不进入公开产物。
3. 启动原版 `scripts/dashboard_server.py`，通过本机回环接口导出所有只读 API。
4. `build/build_site.py` 把完整 API 快照发布为明文 `static-api/*.json`；
   `static-api-shim.js` 直接读取 JSON 并交给原版 `app.js` 渲染，没有密码门、
   WebCrypto 派生密钥或浏览器本地解锁状态。

### 桌面 Widget 源码

`dashboard/widget.*`、`scripts/desktop_widget*`、`scripts/desktop_window_level.mm` 和
`tests/desktop_widget.test.mjs` 是 macOS Electron 桌面盈亏组件的源码快照，随本仓库一起
版本化；构建和运行仍在本地 `LDLChinaStock-V1.1` 中，不影响静态站点。

## 安全说明

- 仓库和 Pages 都是公开的；完整持仓与盈亏数据按部署者要求以明文公开，隐藏金额按钮
  只改变浏览器显示，不会从公开 JSON 中删除数据。
- 私有源数据包仍以加密形式保存，`SOURCE_DATA_KEY` 只存在于 GitHub Actions Secrets。
  服务端导出前会清理 API key、token、password 等凭据文本；公开发布前仍应检查产物，
  避免把凭据随持仓数据一起公开。
- 页面通过 HTTPS 提供，设置了 `noindex,nofollow`，但这只是搜索引擎提示，不构成访问控制。
- 静态部署是只读的。新建/编辑/删除组合、盘中回填、模拟盘作废等写操作会返回只读提示。

## 已知限制

- 行情与新闻的时效取决于 GitHub Actions 的调度；交易时段通常每 5 分钟更新，
  非交易时段基本保持收盘快照。
- 云端 Runner 没有同花顺 CLI 的系统钥匙串，因此同花顺官方报价交叉校验会显示
  不可用；页面仍使用腾讯/新浪公开行情，并在顶部保留数据质量提示。
- 盘中历史曲线只保留最近 10 个交易日（可通过 `--history-days` 调整后重建）。
- 持仓数量、现金、负债来自加密包中的账户快照；发生实际交易后需要重新生成加密包
  并推送，云端不会自动读取券商账户。

## 更新代码或持仓数据

在本地项目目录执行：

```bash
cd AStockDashboard-Web
export SOURCE_DATA_KEY='<仓库 Secret 中的源数据密钥>'
./build/sync_from_project.sh ../LDLChinaStock-V1.1
git add -A
git commit -m "refresh dashboard snapshot"
git push
```

`sync_from_project.sh` 会重新复制 `scripts/`、静态前端和服务端测试，并用最新
`config/`、`data/` 重建 `bundle/source-data.tar.gz.enc`。推送后 Actions 会自动重新发布。

只升级代码、保留现有加密数据包时，无需设置密钥：

```bash
./build/sync_from_project.sh --code-only ../LDLChinaStock-V1.1
```

该模式不会读取或改写 `config/`、`data/` 和加密包，也不会自动提交或推送。
