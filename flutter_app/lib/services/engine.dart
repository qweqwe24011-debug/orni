import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'api_client.dart';

/// Запускает headless Python-движок (engine.py), если он ещё не отвечает.
class EngineLauncher {
  Process? _child;
  IOSink? _logSink;
  String? _logPath;

  bool get ownsEngine => _child != null;

  String get baseUrl {
    final port = Platform.environment['VOICE_ASSISTANT_PORT'] ?? '8765';
    return 'http://127.0.0.1:$port';
  }

  Future<void> ensureRunning(EngineApi api) async {
    if (await _isHealthy(api)) return;
    final projectDir = _findProjectDir();
    if (projectDir == null) {
      throw ApiException(
        'Движок не запущен, а папка проекта с engine.py не найдена. '
        'Запустите через ./run.sh из папки проекта.',
      );
    }
    final enginePath = '$projectDir/engine.py';
    _logPath = '/tmp/voice-assistant-engine.log';
    try {
      _logSink = File(_logPath!).openWrite(mode: FileMode.write);
    } catch (_) {
      _logSink = null;
    }
    try {
      _child = await Process.start(
        'python3',
        ['-u', enginePath],
        workingDirectory: projectDir,
        environment: {
          ...Platform.environment,
          'PYTHONUNBUFFERED': '1',
        },
      );
    } catch (e) {
      throw ApiException('Не удалось запустить движок: $e');
    }
    void logChunk(dynamic data, String prefix) {
      if (data is List<int>) {
        final text = utf8.decode(data, allowMalformed: true);
        try {
          _logSink?.write(text);
        } catch (_) {}
        if (prefix.isNotEmpty) stderr.write(text);
      }
    }

    _child!.stdout.listen((d) => logChunk(d, ''));
    _child!.stderr.listen((d) => logChunk(d, 'err'));
    _child!.exitCode.then((code) async {
      try {
        await _logSink?.flush();
        await _logSink?.close();
      } catch (_) {}
      _logSink = null;
      if (code != 0) {
        stderr.writeln('[engine] exited with $code');
      }
    });

    final deadline = DateTime.now().add(const Duration(seconds: 15));
    while (DateTime.now().isBefore(deadline)) {
      await Future<void>.delayed(const Duration(milliseconds: 250));
      if (await _isHealthy(api)) return;
      if (_child == null) break;
      // Если процесс уже завершился — не ждём впустую.
      // ignore: unawaited_futures
      _child!.exitCode.then((_) => _child = null).catchError((_) => null);
    }
    throw ApiException(_startupError(projectDir));
  }

  Future<bool> _isHealthy(EngineApi api) async {
    try {
      final h = await api.health(timeout: const Duration(milliseconds: 1200));
      return h['ok'] == true;
    } catch (_) {
      return false;
    }
  }

  String _startupError(String projectDir) {
    var tail = '';
    try {
      final f = File(_logPath ?? '');
      if (f.existsSync()) {
        final lines = f.readAsLinesSync();
        tail = lines.length > 8
            ? lines.sublist(lines.length - 8).join('\n')
            : lines.join('\n');
      }
    } catch (_) {}
    final hint = tail.trim().isEmpty ? '' : '\n$tail';
    return 'Движок не запустился из $projectDir.$hint';
  }

  String? _findProjectDir() {
    final candidates = <String>[];
    final envDir = Platform.environment['VOICE_ASSISTANT_PROJECT_DIR'];
    if (envDir != null && envDir.trim().isNotEmpty) {
      candidates.add(envDir.trim());
    }
    candidates.add(Directory.current.path);
    try {
      var dir = File(Platform.resolvedExecutable).parent;
      for (var i = 0; i < 9; i++) {
        candidates.add(dir.path);
        dir = dir.parent;
      }
    } catch (_) {}
    for (final c in candidates) {
      try {
        if (File('$c/engine.py').existsSync()) return c;
      } catch (_) {}
    }
    return null;
  }

  Future<void> dispose() async {
    final child = _child;
    _child = null;
    if (child != null) {
      try {
        child.kill(ProcessSignal.sigterm);
      } catch (_) {}
      try {
        await child.exitCode.timeout(const Duration(seconds: 2));
      } catch (_) {
        try {
          child.kill(ProcessSignal.sigkill);
        } catch (_) {}
      }
    }
    try {
      await _logSink?.flush();
      await _logSink?.close();
    } catch (_) {}
    _logSink = null;
  }
}
