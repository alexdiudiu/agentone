# V3-3B1 Browser 模板与真实运行时

2026-10-26。将V3-3B分为B1运行模板与隔离验证、B2受控出站/工具网关与主Agent真实链路。B1不开放Browser选择，不把离线验收当作任意网站抓取能力。

## 产品与退出条件

复用服务器已有Selenium Chromium镜像，固定内容摘要，不使用latest或隐式拉取。能力环境独立于主Agent，无Workspace、凭据、Docker socket或宿主目录挂载。首轮只允许固定候选容器内的HTTP验收页面，真实Chromium执行JS后提取DOM；不能访问外网、宿主服务或业务文件。此范围仅为运行时验证，不是对最终Browser产品范围的删减。

B1退出证据：真实浏览器版本和有效启动参数；浏览器内部sandbox状态；非root/只读/无出站/无挂载及资源限制；JS动态DOM验证；错误目标拒绝；同名非本租约资源不可控制；按固定实例名回收；独立进程重建适配器后回收；无遗留候选实例。主Agent实际调用、受控公共URL和双重授权仍属于B2。

## 技术契约

固定镜像 `docker.m.daocloud.io/selenium/standalone-chromium@sha256:3400b92f1cddb2dfaaf358654e8f7d83d7be45192fb73c5f28c25faa28d36504`。用途browser、container、1CPU/768MiB、network none，非root1200:1201、只读根、cap-drop ALL、no-new-privileges、pids256、tmpfs/tmp128MiB、独立shm256MiB，无绑定挂载和发布端口。

使用镜像已有Chromium/ChromeDriver及Python标准库W3C WebDriver客户端，不下载Python Selenium包。驱动只监听容器loopback，host通过可信Docker exec传递固定操作，不把WebDriver或CDP地址交给guest。HOME设为临时目录，避免只读用户主目录导致ChromeDriver创建失败；不通过添加no-sandbox或额外权限处理启动问题。

固定host操作为inspect（版本、实际进程参数和chrome://sandbox）、navigate_fixture（指定固定内网验收路径）与extract_fixture（固定只读DOM表达式）；不接受任意JavaScript、URL、路径或命令。所有进程、会话和DOM输出有界，deadline由host检查。create前校验完整固定模板；创建结果未知不能重发，清理确认仍须检查实例身份/名称且在途create已结束。

适配器先作为候选实现存在，不加入当前已启用的host实现目录/基础设施健康配置。否则仅新增候选会改变线上Provider配置指纹。待B2网络与工具边界真实验证后再统一登记、授权和开放UI。

## 真实验证后细化的安全配置

已有镜像的 `/usr/bin/chromium` 包装器强制追加no-sandbox；实际启动改用 `/usr/lib/chromium/chromium`，并以chrome://sandbox和真实参数核验，而非仅检查host传入参数。create只有在namespace/PID及Seccomp-BPF均通过后才返回READY。

主机保留apparmor_restrict_unprivileged_userns=1。候选使用独立agentone-browser-v1配置显式允许userns，不修改docker-default或全局sysctl；验收前加载，实例清零后卸载。固定官方默认拒绝型seccomp文件哈希，在host构造过滤器时另允许chroot调用：cap-drop ALL令原CAP_SYS_CHROOT条件规则失效，而Chromium在自己的新user namespace内需要chroot。容器外层仍无该capability，仍受内核权限检查；不加入SYS_ADMIN、privileged或unconfined。第三方来源和本地变更见[NOTICE](../../deploy/v03/browser-seccomp.NOTICE.md)。

参考：[Selenium Chrome能力](https://www.selenium.dev/documentation/webdriver/browsers/chrome/)、[官方Docker镜像](https://github.com/SeleniumHQ/docker-selenium)、[Playwright Docker对非root与浏览器sandbox的说明](https://playwright.dev/docs/docker)。官方用法帮助选择运行方式，不能代替本机真实参数和sandbox核验。
