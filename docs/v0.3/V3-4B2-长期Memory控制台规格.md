# V3-4B2 长期Memory控制台

日期：2026-10-28。普通作者从Agent列表打开长期记忆管理，也可从会话记忆页进入当前Agent的长期记忆；不增加全局共享Memory菜单。未准备出product_id的草稿先准备版本；读/写权限独立、管理员无内容旁路。

界面支持显式创建namespace、分页浏览含删除标记的记录、查看当前来源与执行状态、按revision编辑JSON值，以及删除前影响预览。预览展示当前值清除、保留的标记/元数据、活动guest及未清理的消息/文件/导出/备份；确认按钮是“删除当前值”，不称彻底遗忘。409显示版本冲突并保留本次编辑文本，用户主动刷新当前版本后再选择重做，不自动更新expected_revision覆盖。

控制台写入通过固定POST actions路由转发，provider严格验证action/create/put/delete字段；record_key在JSON中，不把`.`/`..`等合法KV键解释为路径。只读单条查询另用固定lookup POST（无副作用、CSRF检查、不写journal）支持全部键；列表游标通过严格GET查询转发。原路径只读API保持兼容。

每次变更必须带原幂等键、CSRF及当前Principal。独立memory_requests日志按账户保存原action与payload，仅PENDING保留明文；ACK立即清空payload、只保留摘要/路径元数据。待确认按owner排他，阻止同一owner用新请求绕过未知请求；原请求可重新登录后确认。明确错误清除暂存，未知5xx/断连保留原请求，不换键盲重发。默认不支持用同键重复新内容。

删除主KV不自动删除待确认Console请求；影响预览须补充实际Console暂存状态。直接Provider API仍可删除当前值，不能宣称它已经清除了Console、SQLite页/WAL或备份。待确认明文的页/WAL/备份遗留仍属于后续遗忘账本/恢复门禁，ACK仅逻辑清空，绝不冒充物理擦除。

API/BFF测试覆盖身份/CSRF、严格字段、写只读权限、CAS冲突、幂等恢复与ACK清理、未知不重发、跨账户同owner排他、完整KV键；实际浏览器验证普通作者创建/浏览/来源/编辑/冲突/删除/重载，桌面及390px，无模型/沙箱调用。线上不部署，目录仍planned，实际全副本遗忘和备份恢复门禁待后续完成。
