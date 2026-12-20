// Agent军团工作台原生 App（Flutter）
// 安卓优先，代码兼容 Windows；对接容器后端 /api，5 秒轮询刷新。
import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

void main() => runApp(const LegionApp());

const _openUrlChannel = MethodChannel('legion/open_url');

Future<void> openExternal(BuildContext context, String url) async {
  try {
    await _openUrlChannel.invokeMethod('open', {'url': url});
  } catch (_) {
    await Clipboard.setData(ClipboardData(text: url));
    if (context.mounted) {
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text('链接已复制：$url')));
    }
  }
}

String normalizeServer(String raw) {
  var v = raw.trim();
  while (v.endsWith('/')) {
    v = v.substring(0, v.length - 1);
  }
  if (v.isNotEmpty && !v.startsWith('http://') && !v.startsWith('https://')) {
    v = 'http://$v';
  }
  return v;
}

class ApiException implements Exception {
  ApiException(this.status, this.message);
  final int status;
  final String message;
  @override
  String toString() => message;
}

class Api {
  Api(this.server, this.token);
  String server;
  String token;

  String get base => server.endsWith('/api') ? server : '$server/api';

  String absolute(String url) {
    if (url.startsWith('http://') || url.startsWith('https://')) return url;
    final origin = server.endsWith('/api')
        ? server.substring(0, server.length - 4)
        : server;
    return url.startsWith('/') ? '$origin$url' : '$origin/$url';
  }

  Future<dynamic> request(String method, String path, [Object? body]) async {
    final uri = Uri.parse('$base$path');
    final headers = <String, String>{'Content-Type': 'application/json'};
    if (token.isNotEmpty) headers['Authorization'] = 'Bearer $token';
    http.Response resp;
    try {
      final payload = body == null ? null : jsonEncode(body);
      switch (method) {
        case 'POST':
          resp = await http
              .post(uri, headers: headers, body: payload)
              .timeout(const Duration(seconds: 15));
          break;
        case 'PATCH':
          resp = await http
              .patch(uri, headers: headers, body: payload)
              .timeout(const Duration(seconds: 15));
          break;
        case 'DELETE':
          resp = await http
              .delete(uri, headers: headers)
              .timeout(const Duration(seconds: 15));
          break;
        default:
          resp = await http
              .get(uri, headers: headers)
              .timeout(const Duration(seconds: 15));
      }
    } catch (_) {
      throw ApiException(0, '连不上后端，请检查后端地址与网络');
    }
    if (resp.statusCode >= 400) {
      var detail = '请求失败（${resp.statusCode}）';
      try {
        final data = jsonDecode(utf8.decode(resp.bodyBytes));
        if (data is Map && data['detail'] is String) detail = data['detail'];
      } catch (_) {}
      throw ApiException(resp.statusCode, detail);
    }
    if (resp.bodyBytes.isEmpty) return null;
    return jsonDecode(utf8.decode(resp.bodyBytes));
  }

  Future<dynamic> get(String path) => request('GET', path);
  Future<dynamic> post(String path, [Object? body]) =>
      request('POST', path, body);
  Future<dynamic> patch(String path, Object body) =>
      request('PATCH', path, body);
  Future<dynamic> delete(String path) => request('DELETE', path);
}

typedef Json = Map<String, dynamic>;

List<Json> asList(dynamic v) {
  if (v is List) {
    return v.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
  }
  return <Json>[];
}

String s(dynamic v) => v == null ? '' : v.toString();
int i(dynamic v) => v is num ? v.toInt() : int.tryParse(s(v)) ?? 0;
bool b(dynamic v) => v == true || v == 1 || v == 'true';

const statusLabels = <String, String>{
  'pending_approval': '待审批',
  'queued': '排队中',
  'claimed': '已认领',
  'running': '运行中',
  'review': '待验收',
  'done': '已完成',
  'blocked': '已阻塞',
  'failed': '失败',
  'cancelled': '已取消',
};

Color statusColor(String status) {
  switch (status) {
    case 'running':
    case 'claimed':
      return Colors.lightBlueAccent;
    case 'review':
    case 'pending_approval':
      return Colors.amberAccent;
    case 'done':
      return Colors.greenAccent;
    case 'blocked':
    case 'failed':
      return Colors.redAccent;
    default:
      return Colors.grey;
  }
}

class LegionApp extends StatelessWidget {
  const LegionApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Agent军团工作台',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        brightness: Brightness.dark,
        colorScheme: ColorScheme.fromSeed(
          seedColor: Colors.deepOrange,
          brightness: Brightness.dark,
        ),
        useMaterial3: true,
        inputDecorationTheme: const InputDecorationTheme(
          border: OutlineInputBorder(),
          filled: true,
        ),
        filledButtonTheme: FilledButtonThemeData(
          style: FilledButton.styleFrom(
            minimumSize: const Size.fromHeight(52),
            textStyle: const TextStyle(fontSize: 17),
          ),
        ),
      ),
      home: const BootPage(),
    );
  }
}

class BootPage extends StatefulWidget {
  const BootPage({super.key});
  @override
  State<BootPage> createState() => _BootPageState();
}

class _BootPageState extends State<BootPage> {
  Api? _api;
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    _boot();
  }

  Future<void> _boot() async {
    final prefs = await SharedPreferences.getInstance();
    final server = prefs.getString('server_url') ?? '';
    final token = prefs.getString('mlw_token') ?? '';
    if (server.isNotEmpty && token.isNotEmpty) {
      final api = Api(server, token);
      try {
        await api.get('/channels');
        if (mounted) {
          setState(() {
            _api = api;
            _loading = false;
          });
          return;
        }
      } catch (_) {}
    }
    if (mounted) setState(() => _loading = false);
  }

  @override
  Widget build(BuildContext context) {
    if (_loading) {
      return const Scaffold(body: Center(child: CircularProgressIndicator()));
    }
    if (_api != null) {
      return HomePage(
        api: _api!,
        onLogout: () => setState(() => _api = null),
      );
    }
    return LoginPage(onDone: (api) => setState(() => _api = api));
  }
}

class LoginPage extends StatefulWidget {
  const LoginPage({super.key, required this.onDone});
  final void Function(Api api) onDone;
  @override
  State<LoginPage> createState() => _LoginPageState();
}

class _LoginPageState extends State<LoginPage> {
  final _server = TextEditingController();
  final _password = TextEditingController();
  bool _busy = false;
  String _error = '';

  @override
  void initState() {
    super.initState();
    SharedPreferences.getInstance().then((prefs) {
      _server.text = prefs.getString('server_url') ?? '';
    });
  }

  Future<void> _login() async {
    final server = normalizeServer(_server.text);
    if (server.isEmpty) {
      setState(() => _error = '请填后端地址，如 服务器地址:8930');
      return;
    }
    if (_password.text.isEmpty) {
      setState(() => _error = '请输入密码');
      return;
    }
    setState(() {
      _busy = true;
      _error = '';
    });
    final api = Api(server, '');
    try {
      final status = await api.get('/auth/status');
      if (status is Map && status['setup_done'] != true) {
        if (_password.text.length < 6) {
          throw ApiException(0, '首次使用：密码至少 6 位，将作为总领导密码');
        }
        await api.post('/auth/setup', {'password': _password.text});
      }
      final r = await api.post('/auth/login', {'password': _password.text});
      final token = r is Map ? s(r['token']) : '';
      if (token.isEmpty) throw ApiException(0, '登录失败：后端没返回 token');
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString('server_url', server);
      await prefs.setString('mlw_token', token);
      api.token = token;
      widget.onDone(api);
    } catch (e) {
      setState(() => _error = e.toString());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 440),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const Text('⚔', textAlign: TextAlign.center,
                      style: TextStyle(fontSize: 52)),
                  const SizedBox(height: 8),
                  const Text('Agent军团工作台',
                      textAlign: TextAlign.center,
                      style: TextStyle(
                          fontSize: 26, fontWeight: FontWeight.bold)),
                  const SizedBox(height: 4),
                  const Text('总指挥入口',
                      textAlign: TextAlign.center,
                      style: TextStyle(color: Colors.grey)),
                  const SizedBox(height: 28),
                  TextField(
                    controller: _server,
                    keyboardType: TextInputType.url,
                    decoration: const InputDecoration(
                      labelText: '后端地址',
                      hintText: '如 服务器地址:8930（自动补 http://）',
                    ),
                  ),
                  const SizedBox(height: 16),
                  TextField(
                    controller: _password,
                    obscureText: true,
                    decoration: const InputDecoration(labelText: '密码'),
                    onSubmitted: (_) => _login(),
                  ),
                  if (_error.isNotEmpty) ...[
                    const SizedBox(height: 14),
                    Text(_error,
                        style: const TextStyle(color: Colors.redAccent)),
                  ],
                  const SizedBox(height: 22),
                  FilledButton(
                    onPressed: _busy ? null : _login,
                    child: Text(_busy ? '连接中…' : '登录'),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class HomePage extends StatefulWidget {
  const HomePage({super.key, required this.api, required this.onLogout});
  final Api api;
  final VoidCallback onLogout;
  @override
  State<HomePage> createState() => _HomePageState();
}

class _HomePageState extends State<HomePage> {
  int _tab = 0;
  List<Json> _channels = [];
  List<Json> _agents = [];
  List<Json> _feed = [];
  List<Json> _tasks = [];
  List<Json> _checklist = [];
  int? _channelId;
  Timer? _timer;
  String _error = '';
  final _message = TextEditingController();
  final _feedScroll = ScrollController();

  Api get api => widget.api;

  @override
  void initState() {
    super.initState();
    _refresh();
    _timer = Timer.periodic(const Duration(seconds: 5), (_) => _refresh());
  }

  @override
  void dispose() {
    _timer?.cancel();
    _message.dispose();
    _feedScroll.dispose();
    super.dispose();
  }

  void _toast(String msg) {
    if (mounted) {
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(msg)));
    }
  }

  Future<void> _refresh() async {
    try {
      final channels = asList(await api.get('/channels'));
      final agents = asList(await api.get('/agents'));
      final tasks = asList(await api.get('/tasks'));
      final checklist = asList(await api.get('/checklist'));
      var cid = _channelId;
      if (cid == null || !channels.any((c) => i(c['id']) == cid)) {
        cid = channels.isEmpty ? null : i(channels.first['id']);
      }
      var feed = <Json>[];
      if (cid != null) {
        feed = asList(await api.get('/channels/$cid/feed?limit=100'));
      }
      if (!mounted) return;
      setState(() {
        _channels = channels;
        _agents = agents;
        _tasks = tasks;
        _checklist = checklist;
        _channelId = cid;
        _feed = feed;
        _error = '';
      });
    } on ApiException catch (e) {
      if (e.status == 401) {
        await _logout();
      } else if (mounted) {
        setState(() => _error = e.message);
      }
    } catch (e) {
      if (mounted) setState(() => _error = e.toString());
    }
  }

  Future<void> _logout() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove('mlw_token');
    widget.onLogout();
  }

  Json? get _channel {
    for (final c in _channels) {
      if (i(c['id']) == _channelId) return c;
    }
    return null;
  }

  Future<void> _sendMessage() async {
    final text = _message.text.trim();
    if (text.isEmpty || _channelId == null) return;
    _message.clear();
    try {
      await api.post('/channels/$_channelId/messages', {'body': text});
      await _refresh();
    } catch (e) {
      _toast(e.toString());
    }
  }

  Future<void> _newTaskSheet() async {
    if (_channelId == null) {
      _toast('先选频道');
      return;
    }
    final title = TextEditingController();
    final body = TextEditingController();
    final tags = TextEditingController();
    int? agentId;
    var needsApproval = false;
    var autoAccept = false;
    final enabledAgents = _agents.where((a) => b(a['enabled'])).toList();
    final ok = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setLocal) => Padding(
          padding: EdgeInsets.only(
            left: 20,
            right: 20,
            top: 20,
            bottom: MediaQuery.of(ctx).viewInsets.bottom + 20,
          ),
          child: SingleChildScrollView(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              mainAxisSize: MainAxisSize.min,
              children: [
                const Text('发任务',
                    style:
                        TextStyle(fontSize: 20, fontWeight: FontWeight.bold)),
                const SizedBox(height: 16),
                TextField(
                  controller: title,
                  decoration: const InputDecoration(labelText: '标题'),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: body,
                  minLines: 3,
                  maxLines: 8,
                  decoration: const InputDecoration(labelText: '正文'),
                ),
                const SizedBox(height: 12),
                DropdownButtonFormField<int?>(
                  value: agentId,
                  decoration:
                      const InputDecoration(labelText: '@ 指定成员（可选）'),
                  items: [
                    const DropdownMenuItem<int?>(
                        value: null, child: Text('自动认领')),
                    ...enabledAgents.map((a) => DropdownMenuItem<int?>(
                          value: i(a['id']),
                          child: Text(s(a['name'])),
                        )),
                  ],
                  onChanged: (v) => setLocal(() => agentId = v),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: tags,
                  decoration: const InputDecoration(
                      labelText: '标签（可选，逗号分隔）',
                      hintText: '如 dev, code'),
                ),
                SwitchListTile(
                  title: const Text('需要我审批后才派发'),
                  value: needsApproval,
                  onChanged: (v) => setLocal(() => needsApproval = v),
                ),
                SwitchListTile(
                  title: const Text('免验收（完成直接算过）'),
                  value: autoAccept,
                  onChanged: (v) => setLocal(() => autoAccept = v),
                ),
                const SizedBox(height: 8),
                FilledButton(
                  onPressed: () => Navigator.pop(ctx, true),
                  child: const Text('下发'),
                ),
              ],
            ),
          ),
        ),
      ),
    );
    if (ok != true) return;
    final t = title.text.trim();
    if (t.isEmpty) {
      _toast('标题不能为空');
      return;
    }
    try {
      await api.post('/tasks', {
        'channel_id': _channelId,
        'title': t,
        'body': body.text.trim().isEmpty ? t : body.text.trim(),
        'tags': tags.text
            .split(RegExp(r'[,，\s]+'))
            .where((e) => e.isNotEmpty)
            .toList(),
        'assign_mode': agentId == null ? 'auto' : 'mention',
        if (agentId != null) 'agent_id': agentId,
        'needs_approval': needsApproval,
        'auto_accept': autoAccept,
      });
      _toast('已下发');
      setState(() => _tab = 1);
      await _refresh();
    } catch (e) {
      _toast(e.toString());
    }
  }

  @override
  Widget build(BuildContext context) {
    final titles = ['频道', '任务', '成员', '清单'];
    return Scaffold(
      appBar: AppBar(
        title: Text('⚔ ${titles[_tab]}'),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: '刷新',
            onPressed: _refresh,
          ),
          PopupMenuButton<String>(
            onSelected: (v) {
              if (v == 'logout') _logout();
            },
            itemBuilder: (_) => [
              PopupMenuItem(
                  value: 'server', child: Text('后端：${api.server}')),
              const PopupMenuItem(value: 'logout', child: Text('退出登录')),
            ],
          ),
        ],
      ),
      body: Column(
        children: [
          if (_error.isNotEmpty)
            MaterialBanner(
              content: Text(_error),
              actions: [
                TextButton(onPressed: _refresh, child: const Text('重试')),
              ],
            ),
          Expanded(
            child: IndexedStack(
              index: _tab,
              children: [
                _buildChannelTab(),
                _buildTasksTab(),
                _buildAgentsTab(),
                _buildChecklistTab(),
              ],
            ),
          ),
        ],
      ),
      floatingActionButton: _tab <= 1
          ? FloatingActionButton.extended(
              onPressed: _newTaskSheet,
              icon: const Icon(Icons.add_task),
              label: const Text('发任务'),
            )
          : null,
      bottomNavigationBar: NavigationBar(
        selectedIndex: _tab,
        onDestinationSelected: (v) => setState(() => _tab = v),
        destinations: const [
          NavigationDestination(icon: Icon(Icons.forum), label: '频道'),
          NavigationDestination(icon: Icon(Icons.assignment), label: '任务'),
          NavigationDestination(icon: Icon(Icons.groups), label: '成员'),
          NavigationDestination(
              icon: Icon(Icons.checklist), label: '清单'),
        ],
      ),
    );
  }

  Widget _buildChannelTab() {
    return Column(
      children: [
        SizedBox(
          height: 56,
          child: ListView(
            scrollDirection: Axis.horizontal,
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
            children: _channels.map((c) {
              final selected = i(c['id']) == _channelId;
              return Padding(
                padding: const EdgeInsets.only(right: 8),
                child: ChoiceChip(
                  label: Text('${s(c['icon'])} ${s(c['name'])}'),
                  selected: selected,
                  onSelected: (_) {
                    setState(() => _channelId = i(c['id']));
                    _refresh();
                  },
                ),
              );
            }).toList(),
          ),
        ),
        const Divider(height: 1),
        Expanded(
          child: _feed.isEmpty
              ? const Center(child: Text('暂无消息，下发第一个任务吧'))
              : ListView.builder(
                  controller: _feedScroll,
                  padding: const EdgeInsets.fromLTRB(12, 12, 12, 88),
                  itemCount: _feed.length,
                  itemBuilder: (_, idx) => _feedItem(_feed[idx]),
                ),
        ),
        SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(12, 6, 12, 10),
            child: Row(
              children: [
                Expanded(
                  child: TextField(
                    controller: _message,
                    minLines: 1,
                    maxLines: 4,
                    decoration: InputDecoration(
                      hintText: '在「${s(_channel?['name'])}」发言…',
                      isDense: true,
                    ),
                    onSubmitted: (_) => _sendMessage(),
                  ),
                ),
                const SizedBox(width: 8),
                FilledButton(
                  style: FilledButton.styleFrom(
                      minimumSize: const Size(72, 52)),
                  onPressed: _sendMessage,
                  child: const Text('发送'),
                ),
              ],
            ),
          ),
        ),
      ],
    );
  }

  Widget _feedItem(Json item) {
    if (s(item['kind']) == 'task') {
      return _taskCard(item, compact: true);
    }
    final mine = s(item['author_type']) == 'leader';
    return Align(
      alignment: mine ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.only(bottom: 10),
        padding: const EdgeInsets.all(12),
        constraints: const BoxConstraints(maxWidth: 560),
        decoration: BoxDecoration(
          color: mine
              ? Theme.of(context).colorScheme.primaryContainer
              : Theme.of(context).colorScheme.surfaceContainerHighest,
          borderRadius: BorderRadius.circular(14),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              mine ? '总领导' : s(item['author_name']),
              style: const TextStyle(
                  fontSize: 12, color: Colors.grey, fontWeight: FontWeight.bold),
            ),
            const SizedBox(height: 4),
            SelectableText(s(item['body'])),
          ],
        ),
      ),
    );
  }

  Widget _taskCard(Json t, {bool compact = false}) {
    final status = s(t['status']);
    return Card(
      margin: const EdgeInsets.only(bottom: 10),
      child: InkWell(
        borderRadius: BorderRadius.circular(12),
        onTap: () async {
          await Navigator.push(
            context,
            MaterialPageRoute(
              builder: (_) => TaskDetailPage(api: api, taskId: i(t['id'])),
            ),
          );
          _refresh();
        },
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Expanded(
                    child: Text('#${i(t['id'])} ${s(t['title'])}',
                        style: const TextStyle(
                            fontSize: 16, fontWeight: FontWeight.bold)),
                  ),
                  Chip(
                    label: Text(statusLabels[status] ?? status),
                    backgroundColor: statusColor(status).withOpacity(0.18),
                    side: BorderSide(color: statusColor(status)),
                    visualDensity: VisualDensity.compact,
                  ),
                ],
              ),
              const SizedBox(height: 4),
              Text(
                '成员：${s(t['agent_name']).isEmpty ? '待认领' : s(t['agent_name'])}'
                '${compact ? ' · 点开看产出' : ''}',
                style: const TextStyle(color: Colors.grey),
              ),
              if (!compact && s(t['result']).isNotEmpty) ...[
                const SizedBox(height: 8),
                Text(s(t['result']),
                    maxLines: 4, overflow: TextOverflow.ellipsis),
              ],
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildTasksTab() {
    final order = [
      'pending_approval',
      'running',
      'claimed',
      'queued',
      'review',
      'blocked',
      'failed',
      'done',
      'cancelled',
    ];
    final children = <Widget>[];
    for (final status in order) {
      final group = _tasks.where((t) => s(t['status']) == status).toList();
      if (group.isEmpty) continue;
      children.add(Padding(
        padding: const EdgeInsets.fromLTRB(4, 14, 4, 8),
        child: Text('${statusLabels[status]}（${group.length}）',
            style: TextStyle(
                fontSize: 16,
                fontWeight: FontWeight.bold,
                color: statusColor(status))),
      ));
      children.addAll(group.map((t) => _taskCard(t)));
    }
    if (children.isEmpty) {
      return const Center(child: Text('暂无任务'));
    }
    return RefreshIndicator(
      onRefresh: _refresh,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(12, 4, 12, 88),
        children: children,
      ),
    );
  }

  Widget _buildAgentsTab() {
    if (_agents.isEmpty) return const Center(child: Text('暂无成员'));
    return RefreshIndicator(
      onRefresh: _refresh,
      child: ListView.builder(
        padding: const EdgeInsets.all(12),
        itemCount: _agents.length,
        itemBuilder: (_, idx) {
          final a = _agents[idx];
          final enabled = b(a['enabled']);
          final health = s(a['health']);
          return Card(
            margin: const EdgeInsets.only(bottom: 10),
            child: ListTile(
              leading: Icon(
                Icons.circle,
                size: 14,
                color: !enabled
                    ? Colors.grey
                    : health == 'online'
                        ? Colors.greenAccent
                        : Colors.orangeAccent,
              ),
              title: Text(s(a['name']),
                  style: const TextStyle(fontWeight: FontWeight.bold)),
              subtitle: Text(
                '${s(a['adapter'])} · 运行中 ${i(a['running'])}/${i(a['concurrency'])}'
                '${s(a['role']).isEmpty ? '' : '\n${s(a['role'])}'}',
              ),
              isThreeLine: s(a['role']).isNotEmpty,
              trailing: Switch(
                value: enabled,
                onChanged: (v) async {
                  try {
                    await api.patch('/agents/${i(a['id'])}', {'enabled': v});
                    await _refresh();
                  } catch (e) {
                    _toast(e.toString());
                  }
                },
              ),
            ),
          );
        },
      ),
    );
  }

  Widget _buildChecklistTab() {
    if (_checklist.isEmpty) return const Center(child: Text('常态清单为空'));
    return RefreshIndicator(
      onRefresh: _refresh,
      child: ListView.builder(
        padding: const EdgeInsets.all(12),
        itemCount: _checklist.length,
        itemBuilder: (_, idx) {
          final item = _checklist[idx];
          final done = s(item['status']) == 'done';
          final doing = s(item['status']) == 'doing';
          return Card(
            margin: const EdgeInsets.only(bottom: 10),
            child: ListTile(
              leading: Checkbox(
                value: done,
                onChanged: (v) async {
                  try {
                    await api.patch('/checklist/${i(item['id'])}', {
                      'title': s(item['title']),
                      'note': s(item['note']),
                      'status': v == true ? 'done' : 'todo',
                    });
                    await _refresh();
                  } catch (e) {
                    _toast(e.toString());
                  }
                },
              ),
              title: Text(
                s(item['title']),
                style: TextStyle(
                  decoration: done ? TextDecoration.lineThrough : null,
                ),
              ),
              subtitle: Text(
                '${doing ? '进行中' : done ? '已完成' : '待办'}'
                '${s(item['note']).isEmpty ? '' : '\n${s(item['note'])}'}',
                maxLines: 3,
                overflow: TextOverflow.ellipsis,
              ),
              trailing: FilledButton.tonal(
                style: FilledButton.styleFrom(
                    minimumSize: const Size(76, 48)),
                onPressed: () async {
                  if (_channelId == null) {
                    _toast('先选频道');
                    return;
                  }
                  try {
                    final title = s(item['title']);
                    await api.post('/tasks', {
                      'channel_id': _channelId,
                      'title':
                          title.length > 80 ? title.substring(0, 80) : title,
                      'body': title +
                          (s(item['note']).isEmpty
                              ? ''
                              : '\n\n【上下文】\n${s(item['note'])}'),
                      'assign_mode': 'auto',
                    });
                    await api.patch('/checklist/${i(item['id'])}', {
                      'title': title,
                      'note': s(item['note']),
                      'status': 'doing',
                    });
                    _toast('已下发为任务');
                    setState(() => _tab = 1);
                    await _refresh();
                  } catch (e) {
                    _toast(e.toString());
                  }
                },
                child: const Text('下发'),
              ),
            ),
          );
        },
      ),
    );
  }
}

class TaskDetailPage extends StatefulWidget {
  const TaskDetailPage({super.key, required this.api, required this.taskId});
  final Api api;
  final int taskId;
  @override
  State<TaskDetailPage> createState() => _TaskDetailPageState();
}

class _TaskDetailPageState extends State<TaskDetailPage> {
  Json? _task;
  Timer? _timer;
  String _error = '';

  Api get api => widget.api;

  @override
  void initState() {
    super.initState();
    _load();
    _timer = Timer.periodic(const Duration(seconds: 5), (_) => _load());
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final t = await api.get('/tasks/${widget.taskId}');
      if (t is Map && mounted) {
        setState(() {
          _task = Map<String, dynamic>.from(t);
          _error = '';
        });
      }
    } catch (e) {
      if (mounted) setState(() => _error = e.toString());
    }
  }

  void _toast(String msg) {
    if (mounted) {
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(msg)));
    }
  }

  Future<void> _act(String label, Future<dynamic> Function() fn) async {
    try {
      await fn();
      _toast('$label 已提交');
      await _load();
    } catch (e) {
      _toast(e.toString());
    }
  }

  Future<String?> _opinion(String title) async {
    final c = TextEditingController();
    return showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(title),
        content: TextField(
          controller: c,
          minLines: 2,
          maxLines: 5,
          decoration: const InputDecoration(hintText: '意见（可选）'),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(ctx), child: const Text('取消')),
          FilledButton(
            style: FilledButton.styleFrom(minimumSize: const Size(88, 48)),
            onPressed: () => Navigator.pop(ctx, c.text.trim()),
            child: const Text('确定'),
          ),
        ],
      ),
    );
  }

  bool _isImage(String url) {
    final u = url.toLowerCase();
    return u.endsWith('.png') ||
        u.endsWith('.jpg') ||
        u.endsWith('.jpeg') ||
        u.endsWith('.webp') ||
        u.endsWith('.gif');
  }

  Widget _section(String title, Widget child) {
    return Card(
      margin: const EdgeInsets.only(bottom: 12),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(title,
                style: const TextStyle(
                    fontSize: 15,
                    fontWeight: FontWeight.bold,
                    color: Colors.grey)),
            const SizedBox(height: 8),
            child,
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final t = _task;
    return Scaffold(
      appBar: AppBar(
        title: Text(t == null ? '任务 #${widget.taskId}' : '#${widget.taskId} ${s(t['title'])}'),
        actions: [
          IconButton(icon: const Icon(Icons.refresh), onPressed: _load),
        ],
      ),
      body: t == null
          ? Center(
              child: _error.isEmpty
                  ? const CircularProgressIndicator()
                  : Text(_error),
            )
          : RefreshIndicator(
              onRefresh: _load,
              child: ListView(
                padding: const EdgeInsets.all(12),
                children: [
                  Row(
                    children: [
                      Chip(
                        label: Text(statusLabels[s(t['status'])] ??
                            s(t['status'])),
                        backgroundColor:
                            statusColor(s(t['status'])).withOpacity(0.18),
                        side: BorderSide(color: statusColor(s(t['status']))),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Text(
                            '成员：${s(t['agent_name']).isEmpty ? '待认领' : s(t['agent_name'])}'),
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  _section('📤 任务', SelectableText(s(t['body']))),
                  if (s(t['error']).isNotEmpty)
                    _section(
                      '⚠ 错误',
                      SelectableText(s(t['error']),
                          style: const TextStyle(color: Colors.redAccent)),
                    ),
                  _section(
                    '📥 回复 / 结果',
                    s(t['result']).isEmpty
                        ? const Text('暂无结果', style: TextStyle(color: Colors.grey))
                        : SelectableText(s(t['result'])),
                  ),
                  ..._artifacts(t),
                  ..._events(t),
                  const SizedBox(height: 8),
                  ..._actions(t),
                  const SizedBox(height: 32),
                ],
              ),
            ),
    );
  }

  List<Widget> _artifacts(Json t) {
    final arts = <Json>[
      ...asList(t['artifacts']),
      ...asList(t['attachments']),
    ];
    if (arts.isEmpty) return [];
    return [
      _section(
        '🎬 成果文件',
        Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: arts.map((a) {
            final url = api.absolute(s(a['url']));
            final name = s(a['name']).isEmpty ? url : s(a['name']);
            return Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (_isImage(url))
                    ClipRRect(
                      borderRadius: BorderRadius.circular(10),
                      child: Image.network(url,
                          fit: BoxFit.contain,
                          errorBuilder: (_, __, ___) =>
                              const Text('图片加载失败')),
                    ),
                  const SizedBox(height: 6),
                  OutlinedButton.icon(
                    style: OutlinedButton.styleFrom(
                        minimumSize: const Size.fromHeight(50)),
                    icon: Icon(_isImage(url)
                        ? Icons.image
                        : url.toLowerCase().endsWith('.mp4')
                            ? Icons.play_circle
                            : Icons.open_in_new),
                    label: Text('打开 $name'),
                    onPressed: () => openExternal(context, url),
                  ),
                ],
              ),
            );
          }).toList(),
        ),
      ),
    ];
  }

  List<Widget> _events(Json t) {
    final events = asList(t['events']);
    if (events.isEmpty) return [];
    return [
      _section(
        '过程',
        Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: events.reversed.take(20).map((e) {
            final text = [
              s(e['kind']),
              s(e['stage']),
              s(e['detail']),
              s(e['log']),
            ].where((x) => x.isNotEmpty).join(' · ');
            return Padding(
              padding: const EdgeInsets.only(bottom: 6),
              child: Text('• $text',
                  style: const TextStyle(color: Colors.grey)),
            );
          }).toList(),
        ),
      ),
    ];
  }

  List<Widget> _actions(Json t) {
    final status = s(t['status']);
    final id = widget.taskId;
    final buttons = <Widget>[];
    void add(Widget w) {
      buttons.add(w);
      buttons.add(const SizedBox(height: 10));
    }

    if (status == 'pending_approval') {
      add(FilledButton(
        onPressed: () => _act('批准', () => api.post('/tasks/$id/approve', {})),
        child: const Text('✅ 批准派发'),
      ));
      add(OutlinedButton(
        style: OutlinedButton.styleFrom(minimumSize: const Size.fromHeight(52)),
        onPressed: () async {
          final opinion = await _opinion('拒绝理由');
          if (opinion != null) {
            _act('拒绝',
                () => api.post('/tasks/$id/reject', {'opinion': opinion}));
          }
        },
        child: const Text('拒绝'),
      ));
    }
    if (status == 'review') {
      add(FilledButton(
        onPressed: () => _act('验收通过',
            () => api.post('/tasks/$id/review', {'action': 'accept'})),
        child: const Text('✅ 验收通过'),
      ));
      add(OutlinedButton(
        style: OutlinedButton.styleFrom(minimumSize: const Size.fromHeight(52)),
        onPressed: () async {
          final opinion = await _opinion('退回意见');
          if (opinion != null) {
            _act(
                '退回',
                () => api.post('/tasks/$id/review',
                    {'action': 'return', 'opinion': opinion}));
          }
        },
        child: const Text('退回重做'),
      ));
    }
    if (['queued', 'claimed', 'running', 'pending_approval'].contains(status)) {
      add(OutlinedButton(
        style: OutlinedButton.styleFrom(minimumSize: const Size.fromHeight(52)),
        onPressed: () => _act('取消', () => api.post('/tasks/$id/cancel')),
        child: const Text('取消任务'),
      ));
    }
    if (!['claimed', 'running'].contains(status)) {
      add(OutlinedButton(
        style: OutlinedButton.styleFrom(
          minimumSize: const Size.fromHeight(52),
          foregroundColor: Colors.redAccent,
        ),
        onPressed: () async {
          final ok = await showDialog<bool>(
            context: context,
            builder: (ctx) => AlertDialog(
              title: const Text('删除这个任务？'),
              content: const Text('任务记录一并删除，不可恢复。'),
              actions: [
                TextButton(
                    onPressed: () => Navigator.pop(ctx, false),
                    child: const Text('取消')),
                FilledButton(
                  style: FilledButton.styleFrom(
                      minimumSize: const Size(88, 48)),
                  onPressed: () => Navigator.pop(ctx, true),
                  child: const Text('删除'),
                ),
              ],
            ),
          );
          if (ok == true) {
            try {
              await api.delete('/tasks/$id');
              if (mounted) Navigator.pop(context);
            } catch (e) {
              _toast(e.toString());
            }
          }
        },
        child: const Text('🗑 删除任务'),
      ));
    }
    return buttons;
  }
}
