# Agent军团工作台原生 App（Flutter）

原生 Flutter 客户端，替代套壳版。安卓优先，同一份 Dart 代码兼容 Windows。

- 首次填写后端地址（自动补 `http://`）与登录密码，token 本地持久化
- 频道切换、消息流、发任务（@ 指定成员 / 自动认领、标签、需审批、免验收）
- 任务按状态分组，详情看结果与成果文件（图片预览，视频/文件用系统应用打开）
- 验收 / 退回 / 批准 / 拒绝 / 取消 / 删除
- 成员列表只读 + 启用停用；常态清单勾选与一键下发
- 5 秒轮询刷新；中文深色界面，大按钮单手可用

构建（CI 自动出 debug APK）：

```bash
cd clients/flutter
flutter pub get
flutter build apk --debug
# Windows: flutter build windows
```
