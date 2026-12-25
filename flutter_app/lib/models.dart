class ChatSummary {
  final String id;
  final String title;
  final int count;
  final double updatedAt;

  const ChatSummary({
    required this.id,
    required this.title,
    required this.count,
    required this.updatedAt,
  });

  factory ChatSummary.fromJson(Map<String, dynamic> json) {
    return ChatSummary(
      id: (json['id'] ?? '').toString(),
      title: (json['title'] ?? 'Диалог').toString(),
      count: _toInt(json['count']),
      updatedAt: _toDouble(json['updated_at']),
    );
  }
}

class MessageStats {
  final double? tokPerSec;
  final double? elapsedS;
  final int? evalCount;

  const MessageStats({this.tokPerSec, this.elapsedS, this.evalCount});

  factory MessageStats.fromJson(Map<String, dynamic> json) {
    return MessageStats(
      tokPerSec: json['tok_per_s'] == null ? null : _toDouble(json['tok_per_s']),
      elapsedS: json['elapsed_s'] == null ? null : _toDouble(json['elapsed_s']),
      evalCount: json['eval_count'] == null ? null : _toInt(json['eval_count']),
    );
  }

  String get formatted {
    final parts = <String>[];
    if (tokPerSec != null && tokPerSec! > 0) {
      parts.add('${_fmtNum(tokPerSec!)} ток/с');
    }
    if (elapsedS != null && elapsedS! > 0) {
      parts.add('${_fmtNum(elapsedS!)} с');
    }
    return parts.join('  ·  ');
  }
}

class ChatMessage {
  final String role;
  String content;
  MessageStats? stats;

  ChatMessage({required this.role, required this.content, this.stats});

  factory ChatMessage.fromJson(Map<String, dynamic> json) {
    final statsRaw = json['stats'];
    return ChatMessage(
      role: (json['role'] ?? 'assistant').toString(),
      content: (json['content'] ?? '').toString(),
      stats: statsRaw is Map<String, dynamic>
          ? MessageStats.fromJson(statsRaw)
          : null,
    );
  }

  bool get isUser => role == 'user';
}

class ModelInfo {
  final String name;
  final String id;
  final String displayName;
  final String provider;
  final int size;
  final String parameterSize;
  final String quantization;
  final int contextLength;
  final List<String> capabilities;

  const ModelInfo({
    required this.name,
    this.id = '',
    this.displayName = '',
    this.provider = 'ollama',
    this.size = 0,
    this.parameterSize = '',
    this.quantization = '',
    this.contextLength = 0,
    this.capabilities = const [],
  });

  bool get isApi => provider == 'api' || name.startsWith('api:');
  String get rawId => name.startsWith('api:') ? name.substring(4) : name;

  String get label {
    if (isApi) {
      final d = displayName.trim();
      if (d.isNotEmpty && d.toLowerCase() != rawId.toLowerCase()) {
        return '$d ($rawId)';
      }
      return rawId;
    }
    return name;
  }

  factory ModelInfo.fromJson(Map<String, dynamic> json) {
    final caps = json['capabilities'];
    return ModelInfo(
      name: (json['name'] ?? '').toString(),
      id: (json['id'] ?? '').toString(),
      displayName: (json['display_name'] ?? '').toString(),
      provider: (json['provider'] ?? 'ollama').toString(),
      size: _toInt(json['size']),
      parameterSize: (json['parameter_size'] ?? '').toString(),
      quantization: (json['quantization'] ?? '').toString(),
      contextLength: _toInt(json['context_length']),
      capabilities: caps is List
          ? caps.map((e) => e.toString()).toList(growable: false)
          : const [],
    );
  }
}

class ProviderStatus {
  final bool configured;
  final bool keySet;
  final String baseUrl;
  final String apiKey;
  final String model;
  final String current;
  final int modelCount;

  const ProviderStatus({
    this.configured = false,
    this.keySet = false,
    this.baseUrl = '',
    this.apiKey = '',
    this.model = '',
    this.current = '',
    this.modelCount = 0,
  });

  factory ProviderStatus.fromJson(Map<String, dynamic> json) {
    final models = json['models'];
    return ProviderStatus(
      configured: json['configured'] == true,
      keySet: json['key_set'] == true,
      baseUrl: (json['base_url'] ?? '').toString(),
      apiKey: (json['api_key'] ?? '').toString(),
      model: (json['model'] ?? '').toString(),
      current: (json['current'] ?? '').toString(),
      modelCount: models is List ? models.length : 0,
    );
  }
}

class EngineHealth {
  final String mode;
  final String? recSource;
  final String model;
  final int contextUsed;
  final int contextMax;
  final bool ttsEnabled;
  final bool webEnabled;
  final bool webAvailable;
  final bool apiConfigured;
  final String apiBaseUrl;
  final String apiKey;
  final String apiModel;
  final String workspace;
  final String chatId;
  final bool speaking;
  final String inputDevice;
  final String outputDevice;

  const EngineHealth({
    required this.mode,
    this.recSource,
    required this.model,
    required this.contextUsed,
    required this.contextMax,
    required this.ttsEnabled,
    required this.webEnabled,
    required this.webAvailable,
    required this.apiConfigured,
    required this.apiBaseUrl,
    required this.apiKey,
    required this.apiModel,
    required this.workspace,
    required this.chatId,
    required this.speaking,
    this.inputDevice = '',
    this.outputDevice = '',
  });

  factory EngineHealth.fromJson(Map<String, dynamic> json) {
    return EngineHealth(
      mode: (json['mode'] ?? 'idle').toString(),
      recSource: json['rec_source']?.toString(),
      model: (json['model'] ?? '').toString(),
      contextUsed: _toInt(json['context_used']),
      contextMax: _toInt(json['context_max'], 32768),
      ttsEnabled: json['tts_enabled'] == true,
      webEnabled: json['web_enabled'] == true,
      webAvailable: json['web_available'] == true,
      apiConfigured: json['api_configured'] == true,
      apiBaseUrl: (json['api_base_url'] ?? '').toString(),
      apiKey: (json['api_key'] ?? '').toString(),
      apiModel: (json['api_model'] ?? '').toString(),
      workspace: (json['workspace'] ?? '').toString(),
      chatId: (json['chat_id'] ?? '').toString(),
      speaking: json['speaking'] == true,
      inputDevice: (json['input_device'] ?? '').toString(),
      outputDevice: (json['output_device'] ?? '').toString(),
    );
  }
}

class AudioDevice {
  final String id;
  final String label;
  final bool isDefault;

  const AudioDevice({
    required this.id,
    required this.label,
    this.isDefault = false,
  });

  factory AudioDevice.fromJson(Map<String, dynamic> json) {
    final id = (json['id'] ?? '').toString();
    final label = (json['label'] ?? '').toString().trim();
    return AudioDevice(
      id: id,
      label: label.isEmpty ? id : label,
      isDefault: json['is_default'] == true,
    );
  }
}

class AudioDevices {
  final List<AudioDevice> inputs;
  final List<AudioDevice> outputs;
  final String inputDevice;
  final String outputDevice;

  const AudioDevices({
    this.inputs = const [],
    this.outputs = const [],
    this.inputDevice = '',
    this.outputDevice = '',
  });

  factory AudioDevices.fromJson(Map<String, dynamic> json) {
    List<AudioDevice> parse(dynamic raw) {
      if (raw is! List) return const [];
      return raw
          .whereType<Map>()
          .map((e) => AudioDevice.fromJson(Map<String, dynamic>.from(e)))
          .where((d) => d.id.isNotEmpty)
          .toList();
    }

    return AudioDevices(
      inputs: parse(json['inputs']),
      outputs: parse(json['outputs']),
      inputDevice: (json['input_device'] ?? '').toString(),
      outputDevice: (json['output_device'] ?? '').toString(),
    );
  }
}

class PullProgress {
  final String model;
  final String status;
  final int percent;
  final bool done;
  final bool? ok;

  const PullProgress({
    required this.model,
    required this.status,
    required this.percent,
    required this.done,
    this.ok,
  });

  factory PullProgress.fromJson(Map<String, dynamic> json) {
    return PullProgress(
      model: (json['model'] ?? '').toString(),
      status: (json['status'] ?? '').toString(),
      percent: _toInt(json['percent']),
      done: json['done'] == true,
      ok: json['ok'] is bool ? json['ok'] as bool : null,
    );
  }
}

class UploadResult {
  final bool ok;
  final String model;
  final int size;
  final int fileCount;
  final String? error;

  const UploadResult({
    required this.ok,
    this.model = '',
    this.size = 0,
    this.fileCount = 0,
    this.error,
  });
}

class ApiResult<T> {
  final T? value;
  final String? error;
  final int? statusCode;

  const ApiResult({this.value, this.error, this.statusCode});

  bool get ok => error == null;
}

int _toInt(dynamic v, [int fallback = 0]) {
  if (v is int) return v;
  if (v is num) return v.toInt();
  if (v is String) return int.tryParse(v) ?? fallback;
  return fallback;
}

double _toDouble(dynamic v, [double fallback = 0]) {
  if (v is double) return v;
  if (v is num) return v.toDouble();
  if (v is String) return double.tryParse(v) ?? fallback;
  return fallback;
}

String _fmtNum(double v) {
  if (v == v.roundToDouble()) return v.toStringAsFixed(0);
  return v.toStringAsFixed(1);
}
