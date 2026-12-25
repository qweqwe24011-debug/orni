import 'dart:async';
import 'package:flutter/foundation.dart';

import '../models.dart';
import '../services/api_client.dart';
import '../services/engine.dart';

class AssistantStore extends ChangeNotifier {
  final EngineLauncher launcher = EngineLauncher();
  late final EngineApi api = EngineApi(launcher.baseUrl);

  bool booting = true;
  bool connected = false;
  String? connectionError;

  String mode = 'idle';
  String? recSource;
  bool speaking = false;
  bool ttsEnabled = false;
  bool webEnabled = false;
  bool webAvailable = false;
  String model = '';
  String workspace = '';
  int contextUsed = 0;
  int contextMax = 32768;

  List<ChatSummary> chats = [];
  String activeChatId = '';
  List<ChatMessage> messages = [];

  String thinking = '';
  String streamingAnswer = '';
  bool isStreaming = false;
  String? toolLabel;
  String? notice;
  String? errorMessage;
  String? webQuery;
  bool thoughtsOpen = true;
  int scrollTick = 0;
  int noticeSeq = 0;

  List<ModelInfo> models = [];
  ProviderStatus provider = const ProviderStatus();
  PullProgress? pullProgress;
  bool modelsLoading = false;

  AudioDevices audioDevices = const AudioDevices();
  String inputDevice = '';
  String outputDevice = '';
  bool audioLoading = false;

  StreamSubscription<EngineEvent>? _eventSub;
  bool _disposed = false;
  bool _eventsStarted = false;

  bool get hasEngine => connected;

  String get caption {
    if (mode == 'recording') {
      return recSource == 'wake' ? 'Слушаю вопрос…' : 'Запись… говорите';
    }
    if (mode == 'waiting') return 'Распознаю речь…';
    if (mode == 'thinking') return 'Думаю…';
    if (mode == 'searching') return 'Ищу в интернете…';
    if (mode == 'answering') return 'Отвечаю…';
    if (speaking) return 'Говорю…';
    return 'Готов слушать · скажите «Орнит»';
  }

  bool get isBusy =>
      mode == 'thinking' || mode == 'answering' || mode == 'searching';

  String get modelDisplay {
    if (model.startsWith('api:')) {
      final id = model.substring(4);
      final found = models.where((m) => m.name == model);
      final dn = found.isNotEmpty ? found.first.displayName.trim() : '';
      if (dn.isNotEmpty && dn.toLowerCase() != id.toLowerCase()) {
        return '$dn  ·  API';
      }
      return '$id  ·  API';
    }
    return model.isEmpty ? 'Модель не выбрана' : model;
  }

  ModelInfo? get activeModel {
    for (final m in models) {
      if (m.name == model) return m;
    }
    return null;
  }

  /// Максимальный контекст активной модели (0 — неизвестен).
  int get activeModelContextLimit => activeModel?.contextLength ?? 0;

  String get modelChipLabel {
    if (model.startsWith('api:')) {
      final id = model.substring(4);
      final found = models.where((m) => m.name == model);
      final dn = found.isNotEmpty ? found.first.displayName.trim() : '';
      return dn.isNotEmpty ? dn : id;
    }
    return model.isEmpty ? 'Модель не выбрана' : model;
  }

  Future<void> init() async {
    booting = true;
    connectionError = null;
    _safeNotify();
    try {
      await launcher.ensureRunning(api);
      connected = true;
      _startEvents();
      await _syncAll();
      connectionError = null;
    } catch (e) {
      connected = false;
      connectionError = e.toString();
    }
    booting = false;
    _safeNotify();
  }

  Future<void> retryConnect() => init();

  void _startEvents() {
    if (_eventsStarted) return;
    _eventsStarted = true;
    _eventLoop();
  }

  Future<void> _eventLoop() async {
    while (!_disposed) {
      try {
        final stream = api.events();
        await for (final event in stream) {
          if (_disposed) break;
          _handleEvent(event);
        }
      } catch (_) {
        if (_disposed) break;
      }
      if (_disposed) break;
      await Future<void>.delayed(const Duration(seconds: 2));
      if (_disposed) break;
      try {
        final h = await api.health(timeout: const Duration(seconds: 2));
        if (h['ok'] == true) {
          if (!connected) {
            connected = true;
            connectionError = null;
            booting = false;
          }
          await _syncAll();
        } else {
          connected = false;
          _safeNotify();
        }
      } catch (_) {
        connected = false;
        _safeNotify();
      }
    }
  }

  Future<void> _syncAll() async {
    final h = await api.health(timeout: const Duration(seconds: 5));
    _applyHealth(h);
    try {
      models = await api.models();
    } catch (_) {}
    try {
      provider = await api.provider();
    } catch (_) {}
    try {
      final data = await api.chats();
      _applyChats(data);
    } catch (_) {}
    try {
      final current = await api.currentChat();
      _applyCurrentChat(current);
    } catch (_) {}
    _safeNotify();
  }

  void _applyHealth(Map<String, dynamic> h) {
    final health = EngineHealth.fromJson(h);
    mode = health.mode;
    recSource = health.recSource;
    model = health.model;
    contextUsed = health.contextUsed;
    contextMax = health.contextMax;
    ttsEnabled = health.ttsEnabled;
    webEnabled = health.webEnabled;
    webAvailable = health.webAvailable;
    apiBaseUrlHint = health.apiBaseUrl;
    apiKeyHint = health.apiKey;
    apiModelHint = health.apiModel;
    workspace = health.workspace;
    if (health.chatId.isNotEmpty) activeChatId = health.chatId;
    speaking = health.speaking;
    inputDevice = health.inputDevice;
    outputDevice = health.outputDevice;
  }

  String apiBaseUrlHint = '';
  String apiKeyHint = '';
  String apiModelHint = '';

  void _applyChats(Map<String, dynamic> data) {
    final raw = data['chats'];
    if (raw is List) {
      chats = raw
          .whereType<Map>()
          .map((e) => ChatSummary.fromJson(Map<String, dynamic>.from(e)))
          .toList();
    }
    final active = data['active'];
    if (active is String && active.isNotEmpty) {
      activeChatId = active;
    }
  }

  void _applyCurrentChat(Map<String, dynamic> data) {
    final id = (data['id'] ?? '').toString();
    if (id.isNotEmpty) activeChatId = id;
    final raw = data['messages'];
    messages = raw is List
        ? raw
            .whereType<Map>()
            .map((e) => ChatMessage.fromJson(Map<String, dynamic>.from(e)))
            .toList()
        : [];
    if (data['context_used'] is num) {
      contextUsed = (data['context_used'] as num).toInt();
    }
    streamingAnswer = '';
    isStreaming = false;
    thinking = '';
    toolLabel = null;
    webQuery = null;
    _bumpScroll();
  }

  Future<void> _reloadCurrentChat() async {
    try {
      final data = await api.currentChat();
      _applyCurrentChat(data);
      _safeNotify();
    } catch (_) {}
  }

  void _handleEvent(EngineEvent ev) {
    final p = ev.payload;
    switch (ev.event) {
      case 'mode':
        mode = p.toString();
        if (mode == 'idle') {
          toolLabel = null;
          webQuery = null;
        }
        break;
      case 'rec_source':
        recSource = p?.toString();
        break;
      case 'speaking':
        speaking = p == true;
        break;
      case 'tts':
        ttsEnabled = p == true;
        break;
      case 'web':
        webEnabled = p == true;
        if (webEnabled) {
          notice = 'Веб-поиск включён: запросы уходят в интернет';
          noticeSeq++;
        } else {
          notice = null;
        }
        break;
      case 'model':
        model = p.toString();
        _refreshModelsQuiet();
        break;
      case 'models_changed':
        _refreshModelsQuiet();
        break;
      case 'api_config':
        if (p is Map) {
          final m = Map<String, dynamic>.from(p);
          provider = ProviderStatus.fromJson(m);
          if (m['base_url'] != null) apiBaseUrlHint = m['base_url'].toString();
          if (m['api_key'] != null) apiKeyHint = m['api_key'].toString();
          if (m['model'] != null) apiModelHint = m['model'].toString();
        }
        _refreshModelsQuiet();
        _refreshProviderQuiet();
        break;
      case 'model_pull':
        if (p is Map) {
          pullProgress = PullProgress.fromJson(Map<String, dynamic>.from(p));
          if (pullProgress!.done) {
            _refreshModelsQuiet();
          }
        }
        break;
      case 'chats':
        if (p is Map) {
          _applyChats(Map<String, dynamic>.from(p));
        }
        break;
      case 'chat_loaded':
        if (p is Map) {
          _applyCurrentChat(Map<String, dynamic>.from(p));
          errorMessage = null;
          notice = null;
          toolLabel = null;
          webQuery = null;
        }
        break;
      case 'reset':
        messages = [];
        thinking = '';
        streamingAnswer = '';
        isStreaming = false;
        toolLabel = null;
        webQuery = null;
        errorMessage = null;
        notice = null;
        activeChatId = '';
        contextUsed = 0;
        _bumpScroll();
        break;
      case 'user_text':
        messages.add(ChatMessage(role: 'user', content: p.toString()));
        streamingAnswer = '';
        isStreaming = false;
        thinking = '';
        toolLabel = null;
        webQuery = null;
        errorMessage = null;
        notice = null;
        thoughtsOpen = true;
        _bumpScroll();
        break;
      case 'tool':
        toolLabel = p?.toString();
        break;
      case 'web_query':
        webQuery = p?.toString();
        thoughtsOpen = true;
        break;
      case 'thinking_delta':
        thinking = p.toString();
        break;
      case 'answer_delta':
        streamingAnswer = p.toString();
        isStreaming = true;
        toolLabel = null;
        _bumpScroll();
        break;
      case 'answer_reset':
        streamingAnswer = '';
        isStreaming = false;
        break;
      case 'answer_done':
        if (p is Map) {
          final m = Map<String, dynamic>.from(p);
          final text = (m['text'] ?? streamingAnswer).toString();
          final stopped = m['stopped'] == true;
          if (text.isNotEmpty) {
            final rawStats = m['stats'];
            messages.add(ChatMessage(
              role: 'assistant',
              content: text,
              stats: rawStats is Map
                  ? MessageStats.fromJson(Map<String, dynamic>.from(rawStats))
                  : null,
            ));
          }
          if (m['context_used'] is num) {
            contextUsed = (m['context_used'] as num).toInt();
          }
          if (m['context_max'] is num) {
            contextMax = (m['context_max'] as num).toInt();
          }
          if (stopped) {
            notice = 'Генерация остановлена';
            noticeSeq++;
          }
          streamingAnswer = '';
          isStreaming = false;
          toolLabel = null;
          webQuery = null;
          _bumpScroll();
        }
        break;
      case 'error':
        errorMessage = p?.toString();
        streamingAnswer = '';
        isStreaming = false;
        toolLabel = null;
        webQuery = null;
        notice = null;
        Future<void>.delayed(const Duration(milliseconds: 350), () {
          if (!_disposed && mode == 'idle') _reloadCurrentChat();
        });
        break;
      case 'context':
        if (p is List && p.length >= 2) {
          contextUsed = (p[0] is num) ? (p[0] as num).toInt() : 0;
          contextMax = (p[1] is num) ? (p[1] as num).toInt() : contextMax;
        }
        break;
      case 'notice':
        notice = p?.toString();
        noticeSeq++;
        break;
      case 'notification':
        if (p is Map) {
          final m = Map<String, dynamic>.from(p);
          final title = (m['title'] ?? 'Уведомление').toString().trim();
          final text = (m['text'] ?? '').toString().trim();
          notice = text.isEmpty ? title : '$title: $text';
          noticeSeq++;
        } else if (p != null) {
          notice = p.toString();
          noticeSeq++;
        }
        break;
      case 'audio_devices':
        if (p is Map) {
          final devs = AudioDevices.fromJson(Map<String, dynamic>.from(p));
          audioDevices = devs;
          inputDevice = devs.inputDevice;
          outputDevice = devs.outputDevice;
        }
        break;
    }
    _safeNotify();
  }

  Future<void> _refreshModelsQuiet() async {
    try {
      models = await api.models();
      _safeNotify();
    } catch (_) {}
  }

  Future<void> _refreshProviderQuiet() async {
    try {
      provider = await api.provider();
      _safeNotify();
    } catch (_) {}
  }

  Future<void> refreshModels() async {
    modelsLoading = true;
    _safeNotify();
    try {
      if (provider.configured) {
        final res = await api.configureProvider(fetch: true);
        provider = ProviderStatus.fromJson(res);
        if (res['base_url'] != null) apiBaseUrlHint = res['base_url'].toString();
        if (res['api_key'] != null) apiKeyHint = res['api_key'].toString();
        if (res['model'] != null) apiModelHint = res['model'].toString();
      }
    } catch (_) {}
    await _refreshModelsQuiet();
    await _refreshProviderQuiet();
    modelsLoading = false;
    _safeNotify();
  }

  void _bumpScroll() {
    scrollTick++;
  }

  void _safeNotify() {
    if (!_disposed) notifyListeners();
  }

  // ------------------------------------------------------------- действия

  Future<void> toggle() async {
    try {
      await api.toggle();
    } catch (e) {
      _showTransientError(e.toString());
    }
  }

  Future<void> toggleRctrl() async {
    try {
      await api.toggle(source: 'rctrl');
    } catch (e) {
      _showTransientError(e.toString());
    }
  }

  Future<void> stopOrToggle() async {
    if (mode != 'idle') {
      await toggle();
    } else if (speaking) {
      try {
        await api.stopSpeaking();
      } catch (_) {}
    }
  }

  Future<void> sendText(String text) async {
    final clean = text.trim();
    if (clean.isEmpty) return;
    if (!connected) {
      _showTransientError('Движок недоступен');
      return;
    }
    try {
      await api.sendText(clean);
    } catch (e) {
      _showTransientError(e.toString());
    }
  }

  Future<void> newChat() async {
    try {
      await api.newChat();
    } catch (e) {
      _showTransientError(e.toString());
    }
  }

  Future<void> openChat(String id) async {
    if (id == activeChatId) return;
    try {
      await api.openChat(id);
    } catch (e) {
      _showTransientError(e.toString());
    }
  }

  Future<void> deleteChat(String id) async {
    try {
      await api.deleteChat(id);
    } catch (e) {
      _showTransientError(e.toString());
    }
  }

  Future<bool> selectModel(String name) async {
    try {
      final res = await api.setModel(name);
      if (res['ok'] == true) {
        model = (res['model'] ?? name).toString();
        _safeNotify();
        return true;
      }
      _showTransientError('Не удалось выбрать модель');
    } catch (e) {
      _showTransientError(e.toString());
    }
    return false;
  }

  Future<void> setTts(bool enabled) async {
    try {
      final res = await api.setTts(enabled);
      ttsEnabled = res['tts_enabled'] == true;
      _safeNotify();
    } catch (e) {
      _showTransientError(e.toString());
    }
  }

  Future<void> setWeb(bool enabled) async {
    try {
      final res = await api.setWeb(enabled);
      webEnabled = res['web_enabled'] == true;
      _safeNotify();
    } catch (e) {
      _showTransientError(e.toString());
    }
  }

  void toggleThoughts() {
    thoughtsOpen = !thoughtsOpen;
    _safeNotify();
  }

  void dismissNotice() {
    notice = null;
    _safeNotify();
  }

  void dismissError() {
    errorMessage = null;
    _safeNotify();
  }

  void _showTransientError(String text) {
    errorMessage = text;
    notice = null;
    _safeNotify();
  }

  Future<String?> saveProvider({
    required String baseUrl,
    required String apiKey,
  }) async {
    try {
      final res = await api.configureProvider(
        baseUrl: baseUrl.trim().isEmpty ? null : baseUrl.trim(),
        apiKey: apiKey.trim().isEmpty ? null : apiKey.trim(),
        fetch: true,
      );
      provider = ProviderStatus.fromJson(res);
      if (res['base_url'] != null) apiBaseUrlHint = res['base_url'].toString();
      if (res['api_key'] != null) apiKeyHint = res['api_key'].toString();
      if (res['model'] != null) apiModelHint = res['model'].toString();
      await refreshModels();
      final err = (res['models_error'] ?? '').toString();
      return err.isEmpty ? null : err;
    } catch (e) {
      return e.toString();
    }
  }

  Future<String?> installModel(String name) async {
    final clean = name.trim();
    if (clean.isEmpty) return 'Укажите имя модели';
    try {
      pullProgress = PullProgress(
        model: clean,
        status: 'Запуск загрузки…',
        percent: 0,
        done: false,
      );
      _safeNotify();
      final res = await api.pullModel(clean);
      if (res['ok'] != true) {
        pullProgress = PullProgress(
          model: clean,
          status: 'Уже идёт другая загрузка или импорт',
          percent: 0,
          done: true,
          ok: false,
        );
        _safeNotify();
        return 'Уже идёт другая загрузка или импорт';
      }
      return null;
    } catch (e) {
      pullProgress = PullProgress(
        model: clean,
        status: e.toString(),
        percent: 0,
        done: true,
        ok: false,
      );
      _safeNotify();
      return e.toString();
    }
  }

  Future<String?> deleteModel(String name) async {
    final clean = name.trim();
    if (clean.isEmpty) return 'Не указано имя модели';
    try {
      final res = await api.deleteModel(clean);
      if (res['ok'] != true) {
        return (res['error'] ?? 'Не удалось удалить модель').toString();
      }
      final switched = (res['switched_to'] ?? '').toString().trim();
      final current = (res['current'] ?? '').toString().trim();
      if (current.isNotEmpty) model = current;
      await _refreshModelsQuiet();
      try {
        final h = await api.health(timeout: const Duration(seconds: 3));
        _applyHealth(h);
      } catch (_) {}
      if (switched.isNotEmpty) {
        notice = 'Модель $clean удалена, активной выбрана $switched';
        noticeSeq++;
      }
      _safeNotify();
      return null;
    } catch (e) {
      return e.toString();
    }
  }

  Future<UploadResult> uploadModelFiles({
    required List<String> paths,
    String? model,
    bool select = false,
    void Function(int sent, int total)? onProgress,
  }) async {
    final res = await api.uploadModels(
      paths: paths,
      model: model,
      select: select,
      onProgress: onProgress,
    );
    if (res.ok) {
      await refreshModels();
    }
    return res;
  }

  Future<void> loadAudioDevices() async {
    if (audioLoading) return;
    audioLoading = true;
    _safeNotify();
    try {
      final res = await api.audioDevices();
      audioDevices = AudioDevices.fromJson(res);
      inputDevice = audioDevices.inputDevice;
      outputDevice = audioDevices.outputDevice;
    } catch (e) {
      _showTransientError(e.toString());
    } finally {
      audioLoading = false;
      _safeNotify();
    }
  }

  Future<String?> applyAudioDevices({
    String? inputDevice,
    String? outputDevice,
    bool test = false,
  }) async {
    try {
      final res = await api.applyAudio(
        inputDevice: inputDevice,
        outputDevice: outputDevice,
        test: test,
      );
      if (res['ok'] == false) {
        final err = (res['error'] ?? 'Не удалось применить устройства').toString();
        return err;
      }
      audioDevices = AudioDevices.fromJson(res);
      this.inputDevice = audioDevices.inputDevice;
      this.outputDevice = audioDevices.outputDevice;
      _safeNotify();
      return null;
    } catch (e) {
      return e.toString();
    }
  }

  Future<String?> setContextMax(int value) async {
    try {
      final res = await api.setContext(value);
      if (res['ok'] != true) {
        return (res['error'] ?? 'Не удалось изменить размер контекста').toString();
      }
      if (res['context_max'] is num) {
        contextMax = (res['context_max'] as num).toInt();
      }
      if (res['context_used'] is num) {
        contextUsed = (res['context_used'] as num).toInt();
      }
      _safeNotify();
      return null;
    } catch (e) {
      return e.toString();
    }
  }

  Future<void> shutdown() async {
    _disposed = true;
    await _eventSub?.cancel();
    api.close();
    await launcher.dispose();
  }
}
