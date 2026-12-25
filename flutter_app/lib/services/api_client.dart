import 'dart:async';
import 'dart:convert';
import 'dart:io';

import '../models.dart';

class ApiException implements Exception {
  final String message;
  final int? statusCode;

  ApiException(this.message, [this.statusCode]);

  @override
  String toString() => message;
}

class EngineEvent {
  final String event;
  final dynamic payload;

  const EngineEvent(this.event, this.payload);
}

class EngineApi {
  final String baseUrl;
  final HttpClient _client;
  final HttpClient _sseClient;

  EngineApi(this.baseUrl)
      : _client = HttpClient()
          ..connectionTimeout = const Duration(seconds: 4)
          ..idleTimeout = const Duration(seconds: 15),
        _sseClient = HttpClient()
          ..connectionTimeout = const Duration(seconds: 4)
          ..idleTimeout = const Duration(hours: 1);

  Uri _uri(String path) => Uri.parse('$baseUrl$path');

  Future<Map<String, dynamic>> _decodeResponse(
    HttpClientResponse response,
  ) async {
    final text = await utf8.decoder.bind(response).join();
    Map<String, dynamic>? json;
    try {
      final decoded = jsonDecode(text);
      if (decoded is Map<String, dynamic>) json = decoded;
    } catch (_) {
      json = null;
    }
    if (response.statusCode >= 200 && response.statusCode < 300) {
      return json ?? <String, dynamic>{};
    }
    final msg = json != null && json['error'] != null
        ? json['error'].toString()
        : (text.trim().isNotEmpty
            ? text.trim()
            : 'HTTP ${response.statusCode}');
    throw ApiException(msg, response.statusCode);
  }

  Future<Map<String, dynamic>> getJson(
    String path, {
    Duration timeout = const Duration(seconds: 15),
  }) async {
    try {
      final req = await _client.getUrl(_uri(path)).timeout(timeout);
      req.headers.set('Accept', 'application/json');
      final resp = await req.close().timeout(timeout);
      return await _decodeResponse(resp).timeout(timeout);
    } on ApiException {
      rethrow;
    } on TimeoutException {
      throw ApiException('Превышено время ожидания ответа движка');
    } on SocketException catch (e) {
      throw ApiException('Движок недоступен: ${e.message}');
    } on HttpException catch (e) {
      throw ApiException('Ошибка HTTP: ${e.message}');
    }
  }

  Future<Map<String, dynamic>> postJson(
    String path,
    Map<String, dynamic> body, {
    Duration timeout = const Duration(seconds: 60),
  }) async {
    try {
      final bytes = utf8.encode(jsonEncode(body));
      final req = await _client.postUrl(_uri(path)).timeout(timeout);
      req.headers.set('Content-Type', 'application/json; charset=utf-8');
      req.headers.set('Accept', 'application/json');
      req.contentLength = bytes.length;
      req.add(bytes);
      final resp = await req.close().timeout(timeout);
      return await _decodeResponse(resp).timeout(timeout);
    } on ApiException {
      rethrow;
    } on TimeoutException {
      throw ApiException('Превышено время ожидания ответа движка');
    } on SocketException catch (e) {
      throw ApiException('Движок недоступен: ${e.message}');
    } on HttpException catch (e) {
      throw ApiException('Ошибка HTTP: ${e.message}');
    }
  }

  Future<Map<String, dynamic>> health({Duration timeout = const Duration(seconds: 2)}) =>
      getJson('/api/health', timeout: timeout);

  Future<List<ModelInfo>> models() async {
    final data = await getJson('/api/models', timeout: const Duration(seconds: 12));
    final raw = data['models'];
    if (raw is! List) return const [];
    return raw
        .whereType<Map>()
        .map((e) => ModelInfo.fromJson(Map<String, dynamic>.from(e)))
        .where((m) => m.name.isNotEmpty)
        .toList();
  }

  Future<Map<String, dynamic>> chats() => getJson('/api/chats');

  Future<Map<String, dynamic>> currentChat() => getJson('/api/chat/current');

  Future<ProviderStatus> provider() async {
    final data = await getJson('/api/provider');
    return ProviderStatus.fromJson(data);
  }

  Future<Map<String, dynamic>> configureProvider({
    String? baseUrl,
    String? apiKey,
    String? model,
    bool select = false,
    bool fetch = true,
  }) {
    return postJson(
      '/api/provider',
      {
        if (baseUrl != null) 'base_url': baseUrl,
        if (apiKey != null) 'api_key': apiKey,
        if (model != null) 'model': model,
        'select': select,
        'fetch': fetch,
      },
      timeout: const Duration(seconds: 45),
    );
  }

  Future<Map<String, dynamic>> setModel(String model) =>
      postJson('/api/model', {'model': model}, timeout: const Duration(seconds: 10));

  Future<Map<String, dynamic>> sendText(String text) =>
      postJson('/api/transcription', {'text': text}, timeout: const Duration(seconds: 10));

  Future<Map<String, dynamic>> toggle({String? source}) =>
      postJson(source == null ? '/api/toggle' : '/api/toggle?source=$source', {});

  Future<Map<String, dynamic>> reset() => postJson('/api/reset', {});

  Future<Map<String, dynamic>> newChat() => postJson('/api/chats/new', {});

  Future<Map<String, dynamic>> openChat(String id) =>
      postJson('/api/chats/open', {'id': id});

  Future<Map<String, dynamic>> deleteChat(String id) =>
      postJson('/api/chats/delete', {'id': id});

  Future<Map<String, dynamic>> setTts(bool enabled) =>
      postJson('/api/tts', {'enabled': enabled});

  Future<Map<String, dynamic>> setWeb(bool enabled) =>
      postJson('/api/web', {'enabled': enabled});

  Future<Map<String, dynamic>> stopSpeaking() =>
      postJson('/api/stop_speaking', {});

  Future<Map<String, dynamic>> pullModel(String model) =>
      postJson('/api/models/pull', {'model': model}, timeout: const Duration(seconds: 10));

  Future<Map<String, dynamic>> deleteModel(String model) =>
      postJson('/api/models/delete', {'model': model}, timeout: const Duration(seconds: 90));

  Future<Map<String, dynamic>> setContext(int numCtx) =>
      postJson('/api/context', {'num_ctx': numCtx}, timeout: const Duration(seconds: 10));

  Future<Map<String, dynamic>> audioDevices() =>
      getJson('/api/audio/devices', timeout: const Duration(seconds: 10));

  Future<Map<String, dynamic>> applyAudio({
    String? inputDevice,
    String? outputDevice,
    bool test = false,
  }) {
    return postJson(
      '/api/audio',
      {
        if (inputDevice != null) 'input_device': inputDevice,
        if (outputDevice != null) 'output_device': outputDevice,
        if (test) 'test': true,
      },
      timeout: const Duration(seconds: 10),
    );
  }

  Future<UploadResult> uploadModels({
    required List<String> paths,
    String? model,
    bool select = false,
    void Function(int sent, int total)? onProgress,
  }) async {
    if (paths.isEmpty) {
      return const UploadResult(ok: false, error: 'Файлы не выбраны');
    }
    final boundary = '----VoiceAssistant${DateTime.now().microsecondsSinceEpoch}';
    final parts = <_MultipartPart>[];
    if (model != null && model.trim().isNotEmpty) {
      parts.add(_MultipartPart.bytes(
        utf8.encode(
          '--$boundary\r\n'
          'Content-Disposition: form-data; name="model"\r\n\r\n'
          '${model.trim()}\r\n',
        ),
      ));
    }
    parts.add(_MultipartPart.bytes(
      utf8.encode(
        '--$boundary\r\n'
        'Content-Disposition: form-data; name="select"\r\n\r\n'
        '${select ? '1' : '0'}\r\n',
      ),
    ));
    final files = <File>[];
    var total = 0;
    for (final p in parts) {
      total += p.length;
    }
    final fhs = <RandomAccessFile>[];
    try {
      for (final path in paths) {
        final file = File(path);
        if (!await file.exists()) {
          return UploadResult(ok: false, error: 'Файл не найден: $path');
        }
        final len = await file.length();
        final name = path.split(Platform.pathSeparator).last;
        final header = utf8.encode(
          '--$boundary\r\n'
          'Content-Disposition: form-data; name="file"; filename="$name"\r\n'
          'Content-Type: application/octet-stream\r\n\r\n',
        );
        parts.add(_MultipartPart.bytes(header));
        parts.add(_MultipartPart.file(file, len));
        parts.add(_MultipartPart.bytes(utf8.encode('\r\n')));
        total += header.length + len + 2;
        files.add(file);
      }
      final tail = utf8.encode('--$boundary--\r\n');
      parts.add(_MultipartPart.bytes(tail));
      total += tail.length;
      for (final part in parts.where((p) => p.file != null)) {
        fhs.add(await part.file!.open());
      }

      final req = await _client
          .postUrl(_uri('/api/models/upload'))
          .timeout(const Duration(seconds: 20));
      req.headers.set('Content-Type', 'multipart/form-data; boundary=$boundary');
      req.headers.set('Accept', 'application/json');
      req.contentLength = total;

      var sent = 0;
      var fileIdx = 0;
      final chunk = List<int>.filled(256 * 1024, 0);
      for (final part in parts) {
        if (part.file != null) {
          final raf = fhs[fileIdx++];
          var remaining = part.length;
          while (remaining > 0) {
            final want = remaining < chunk.length ? remaining : chunk.length;
            final n = await raf.readInto(chunk, 0, want);
            if (n <= 0) break;
            req.add(chunk.sublist(0, n));
            sent += n;
            remaining -= n;
            onProgress?.call(sent, total);
            await Future<void>.delayed(Duration.zero);
          }
        } else if (part.bytes != null) {
          req.add(part.bytes!);
          sent += part.bytes!.length;
          onProgress?.call(sent, total);
        }
      }
      final resp = await req.close();
      final data = await _decodeResponse(resp);
      return UploadResult(
        ok: data['ok'] == true,
        model: (data['model'] ?? '').toString(),
        size: (data['size'] is num) ? (data['size'] as num).toInt() : 0,
        fileCount: data['files'] is List ? (data['files'] as List).length : paths.length,
      );
    } on ApiException catch (e) {
      return UploadResult(ok: false, error: e.message);
    } on SocketException catch (e) {
      return UploadResult(ok: false, error: 'Движок недоступен: ${e.message}');
    } on FileSystemException catch (e) {
      return UploadResult(ok: false, error: 'Ошибка файла: ${e.message}');
    } catch (e) {
      return UploadResult(ok: false, error: 'Ошибка загрузки: $e');
    } finally {
      for (final raf in fhs) {
        try {
          await raf.close();
        } catch (_) {}
      }
    }
  }

  /// Поток событий бэкенда (SSE). Переподключение — на стороне store.
  Stream<EngineEvent> events() async* {
    final req = await _sseClient.getUrl(_uri('/api/events'));
    req.headers.set('Accept', 'text/event-stream');
    req.headers.set('Cache-Control', 'no-cache');
    final resp = await req.close();
    if (resp.statusCode != 200) {
      throw ApiException('SSE HTTP ${resp.statusCode}', resp.statusCode);
    }
    String? eventName;
    final dataLines = <String>[];
    try {
      await for (final line
          in resp.transform(utf8.decoder).transform(const LineSplitter())) {
        if (line.isEmpty) {
          if (dataLines.isNotEmpty) {
            final raw = dataLines.join('\n');
            dynamic payload;
            try {
              payload = jsonDecode(raw);
            } catch (_) {
              payload = raw;
            }
            yield EngineEvent(eventName ?? 'message', payload);
            dataLines.clear();
          }
          eventName = null;
        } else if (line.startsWith(':')) {
          continue;
        } else if (line.startsWith('event:')) {
          eventName = line.substring(6).trim();
        } else if (line.startsWith('data:')) {
          dataLines.add(line.substring(5).trimLeft());
        }
      }
    } finally {
      try {
        await resp.detachSocket().then((s) => s.destroy());
      } catch (_) {}
    }
  }

  void close() {
    _client.close(force: true);
    _sseClient.close(force: true);
  }
}

class _MultipartPart {
  final List<int>? bytes;
  final File? file;
  final int length;

  _MultipartPart.bytes(List<int> data)
      : bytes = data,
        file = null,
        length = data.length;

  _MultipartPart.file(File f, this.length)
      : bytes = null,
        file = f;
}
