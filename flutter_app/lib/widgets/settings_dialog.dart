import 'dart:io';

import 'package:flutter/material.dart';

import '../models.dart';
import '../store/assistant_store.dart';
import '../theme.dart';

class SettingsDialog extends StatefulWidget {
  final AssistantStore store;
  final VoidCallback onClose;

  const SettingsDialog({
    super.key,
    required this.store,
    required this.onClose,
  });

  @override
  State<SettingsDialog> createState() => _SettingsDialogState();
}

class _SettingsDialogState extends State<SettingsDialog> {
  late final TextEditingController _baseCtrl;
  late final TextEditingController _keyCtrl;
  late final TextEditingController _installCtrl;
  late final TextEditingController _uploadNameCtrl;
  late final TextEditingController _contextCtrl;

  bool _apiBusy = false;
  String? _apiStatus;
  bool _apiError = false;
  bool _showKey = false;
  String? _busyModel;
  String? _deletingModel;
  String? _modelStatus;
  bool _modelError = false;
  bool _installBusy = false;

  bool _contextBusy = false;
  String? _contextStatus;
  bool _contextError = false;
  String? _audioStatus;
  bool _audioError = false;
  String? _linkStatus;
  bool _linkError = false;

  List<String> _selectedFiles = [];
  bool _uploadBusy = false;
  bool _uploadSelectActive = false;
  int _uploadSent = 0;
  int _uploadTotal = 0;
  String? _uploadStatus;
  bool _uploadError = false;

  @override
  void initState() {
    super.initState();
    final s = widget.store;
    final initialBase = s.provider.baseUrl.isNotEmpty
        ? s.provider.baseUrl
        : s.apiBaseUrlHint;
    _baseCtrl = TextEditingController(text: initialBase);
    _keyCtrl = TextEditingController();
    _installCtrl = TextEditingController(text: 'mimo-v2.6:9b');
    _uploadNameCtrl = TextEditingController();
    _contextCtrl = TextEditingController(text: '${s.contextMax}');
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      if (s.provider.configured) widget.store.refreshModels();
      widget.store.loadAudioDevices();
    });
  }

  @override
  void dispose() {
    _baseCtrl.dispose();
    _keyCtrl.dispose();
    _installCtrl.dispose();
    _uploadNameCtrl.dispose();
    _contextCtrl.dispose();
    super.dispose();
  }

  Future<void> _saveContext() async {
    if (_contextBusy) return;
    final raw = _contextCtrl.text.trim().replaceAll(' ', '');
    final value = int.tryParse(raw);
    if (value == null) {
      setState(() {
        _contextStatus = 'Введите целое число токенов, например 32768.';
        _contextError = true;
      });
      return;
    }
    if (value < _kMinContext || value > _kMaxContext) {
      setState(() {
        _contextStatus = 'Допустимый размер контекста — от ${_groupNum(_kMinContext)} '
            'до ${_groupNum(_kMaxContext)} токенов.';
        _contextError = true;
      });
      return;
    }
    final limit = widget.store.activeModelContextLimit;
    if (limit > 0 && value > limit) {
      setState(() {
        final active = widget.store.model;
        _contextStatus = 'Модель $active поддерживает максимум '
            '${_groupNum(limit)} токенов контекста.';
        _contextError = true;
      });
      return;
    }
    setState(() {
      _contextBusy = true;
      _contextStatus = 'Сохраняю размер контекста…';
      _contextError = false;
    });
    final err = await widget.store.setContextMax(value);
    if (!mounted) return;
    setState(() {
      _contextBusy = false;
      _contextCtrl.text = '${widget.store.contextMax}';
      if (err == null) {
        _contextStatus = 'Сохранено: ${_groupNum(widget.store.contextMax)} токенов. '
            'Применится к следующим запросам.';
        _contextError = false;
      } else {
        _contextStatus = err;
        _contextError = true;
      }
    });
  }

  Future<void> _applyAudio({String? inputDevice, String? outputDevice, bool test = false}) async {
    setState(() {
      _audioStatus = test ? 'Воспроизвожу звук «дзинь»…' : 'Применяю устройства…';
      _audioError = false;
    });
    final err = await widget.store.applyAudioDevices(
      inputDevice: inputDevice,
      outputDevice: outputDevice,
      test: test,
    );
    if (!mounted) return;
    setState(() {
      if (err == null) {
        _audioStatus = test
            ? 'Звук отправлен на выбранный динамик.'
            : 'Устройства сохранены и применены.';
        _audioError = false;
      } else {
        _audioStatus = err;
        _audioError = true;
      }
    });
  }

  Future<void> _openOllamaSearch() async {
    const url = 'https://ollama.com/search';
    try {
      if (Platform.isLinux) {
        await Process.start('xdg-open', [url], mode: ProcessStartMode.detached);
      } else if (Platform.isMacOS) {
        await Process.start('open', [url], mode: ProcessStartMode.detached);
      } else {
        throw UnsupportedError('Откройте ссылку вручную: $url');
      }
      if (!mounted) return;
      setState(() {
        _linkStatus = 'Открываю $url в браузере…';
        _linkError = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _linkStatus = 'Не удалось открыть браузер ($e). Ссылка: $url';
        _linkError = true;
      });
    }
  }

  Future<void> _saveApi() async {
    if (_apiBusy) return;
    final s = widget.store;
    final base = _baseCtrl.text.trim();
    final key = _keyCtrl.text.trim();
    if (base.isEmpty && s.provider.baseUrl.isEmpty && s.apiBaseUrlHint.isEmpty) {
      setState(() {
        _apiStatus = 'Укажите базовый URL API.';
        _apiError = true;
      });
      return;
    }
    if (key.isEmpty && !s.provider.keySet && s.apiKeyHint.isEmpty) {
      setState(() {
        _apiStatus = 'Укажите API-ключ.';
        _apiError = true;
      });
      return;
    }
    setState(() {
      _apiBusy = true;
      _apiStatus = 'Проверяю API и получаю список моделей…';
      _apiError = false;
    });
    final err = await s.saveProvider(baseUrl: base, apiKey: key);
    if (!mounted) return;
    setState(() {
      _apiBusy = false;
      if (s.provider.baseUrl.isNotEmpty) {
        _baseCtrl.text = s.provider.baseUrl;
      }
      if (err == null || err.isEmpty) {
        _keyCtrl.clear();
        final apiCount = s.models.where((m) => m.isApi).length;
        _apiStatus = 'API подключён: доступно моделей — $apiCount. '
            'Выберите модель в разделе «Модель».';
        _apiError = false;
      } else {
        _keyCtrl.clear();
        _apiStatus = 'Настройки API сохранены, но список моделей не получен: $err';
        _apiError = true;
      }
    });
  }

  Future<void> _selectModel(String name) async {
    if (_busyModel != null || _deletingModel != null) return;
    setState(() => _busyModel = name);
    final ok = await widget.store.selectModel(name);
    if (!mounted) return;
    setState(() {
      _busyModel = null;
      if (!ok) {
        _apiStatus = null;
      }
    });
  }

  Future<void> _deleteModel(String name) async {
    if (_deletingModel != null || _busyModel != null) return;
    setState(() {
      _deletingModel = name;
      _modelStatus = 'Удаляю модель $name…';
      _modelError = false;
    });
    final err = await widget.store.deleteModel(name);
    if (!mounted) return;
    setState(() {
      _deletingModel = null;
      if (err == null) {
        _modelStatus = 'Модель удалена: $name';
        _modelError = false;
        final active = widget.store.model;
        if (active.isNotEmpty) {
          _contextCtrl.text = '${widget.store.contextMax}';
        }
      } else {
        _modelStatus = err;
        _modelError = true;
      }
    });
  }

  Future<void> _installModel() async {
    if (_installBusy) return;
    final name = _installCtrl.text.trim();
    if (name.isEmpty) return;
    setState(() => _installBusy = true);
    await widget.store.installModel(name);
    if (!mounted) return;
    setState(() => _installBusy = false);
  }

  Future<void> _pickFiles() async {
    if (_uploadBusy) return;
    try {
      final res = await Process.run('zenity', [
        '--file-selection',
        '--multiple',
        '--separator=\n',
        '--title=Выберите GGUF-модели',
        '--file-filter=Модели GGUF | *.gguf',
        '--file-filter=Все файлы | *',
      ]);
      if (res.exitCode != 0) return;
      final raw = (res.stdout ?? '').toString();
      final files = raw
          .split('\n')
          .map((e) => e.trim())
          .where((e) => e.isNotEmpty)
          .toList();
      if (files.isEmpty) return;
      setState(() {
        _selectedFiles = files;
        _uploadStatus = null;
        _uploadError = false;
        _uploadSent = 0;
        _uploadTotal = 0;
        if (_uploadNameCtrl.text.trim().isEmpty && files.length == 1) {
          final base = files.first.split(Platform.pathSeparator).last;
          _uploadNameCtrl.text = base.replaceAll(RegExp(r'\.gguf$', caseSensitive: false), '');
        }
      });
    } catch (e) {
      setState(() {
        _uploadStatus = 'Не удалось открыть выбор файлов: $e';
        _uploadError = true;
      });
    }
  }

  Future<void> _upload() async {
    if (_uploadBusy || _selectedFiles.isEmpty) return;
    setState(() {
      _uploadBusy = true;
      _uploadSent = 0;
      _uploadTotal = 0;
      _uploadStatus = 'Подготовка загрузки…';
      _uploadError = false;
    });
    var lastPct = -1;
    final res = await widget.store.uploadModelFiles(
      paths: _selectedFiles,
      model: _uploadNameCtrl.text.trim().isEmpty
          ? null
          : _uploadNameCtrl.text.trim(),
      select: _uploadSelectActive,
      onProgress: (sent, total) {
        if (!mounted) return;
        final pct = total > 0 ? (100 * sent / total).round() : 0;
        if (pct == lastPct) return;
        lastPct = pct;
        setState(() {
          _uploadSent = sent;
          _uploadTotal = total;
          _uploadStatus = 'Загрузка и импорт… $pct%';
        });
      },
    );
    if (!mounted) return;
    setState(() {
      _uploadBusy = false;
      if (res.ok) {
        _uploadStatus =
            'Модель импортирована: ${res.model}  ·  файлов: ${res.fileCount}';
        _uploadError = false;
        _selectedFiles = [];
        _uploadNameCtrl.clear();
      } else {
        _uploadStatus = res.error ?? 'Не удалось импортировать модель';
        _uploadError = true;
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final s = widget.store;
    final maxH = MediaQuery.of(context).size.height * 0.86;
    return Material(
      color: Colors.transparent,
      child: Stack(
        children: [
          Positioned.fill(
            child: GestureDetector(
              onTap: widget.onClose,
              child: Container(color: const Color(0xB3000000)),
            ),
          ),
          Center(
            child: TweenAnimationBuilder<double>(
              tween: Tween(begin: 0, end: 1),
              duration: const Duration(milliseconds: 180),
              curve: Curves.easeOutCubic,
              builder: (context, t, child) => Opacity(
                opacity: t,
                child: Transform.translate(
                  offset: Offset(0, 10 * (1 - t)),
                  child: child,
                ),
              ),
              child: ConstrainedBox(
                constraints: BoxConstraints(maxWidth: 660, maxHeight: maxH),
                child: Container(
                  decoration: BoxDecoration(
                    color: const Color(0xFF111111),
                    borderRadius: BorderRadius.circular(18),
                    border: Border.all(color: AppColors.borderStrong),
                    boxShadow: const [
                      BoxShadow(
                        color: Color(0x99000000),
                        blurRadius: 40,
                        offset: Offset(0, 16),
                      ),
                    ],
                  ),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      _buildHeader(),
                      const Divider(height: 1, color: AppColors.border),
                      Flexible(
                        child: Scrollbar(
                          child: SingleChildScrollView(
                            padding: const EdgeInsets.fromLTRB(22, 18, 22, 22),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.stretch,
                              children: [
                                _buildModelCard(s),
                                const SizedBox(height: 14),
                                _buildContextCard(s),
                                const SizedBox(height: 14),
                                _buildAudioCard(s),
                                const SizedBox(height: 14),
                                _buildApiCard(s),
                                const SizedBox(height: 14),
                                _buildInstallCard(s),
                                const SizedBox(height: 14),
                                _buildUploadCard(),
                              ],
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildHeader() {
    return Padding(
      padding: const EdgeInsets.fromLTRB(24, 18, 16, 16),
      child: Row(
        children: [
          const Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'НАСТРОЙКИ',
                  style: TextStyle(
                    color: AppColors.text,
                    fontSize: 14,
                    fontWeight: FontWeight.w700,
                    letterSpacing: 2.2,
                  ),
                ),
                SizedBox(height: 4),
                Text(
                  'Модель, контекст, звук, внешний API и установка моделей',
                  style: TextStyle(color: AppColors.textFaint, fontSize: 11.5),
                ),
              ],
            ),
          ),
          _IconTap(
            icon: Icons.close_rounded,
            tooltip: 'Закрыть (Esc)',
            onTap: widget.onClose,
          ),
        ],
      ),
    );
  }

  Widget _card({
    required String title,
    String? hint,
    required List<Widget> children,
  }) {
    return Container(
      padding: const EdgeInsets.fromLTRB(16, 14, 16, 16),
      decoration: BoxDecoration(
        color: AppColors.surface,
        borderRadius: BorderRadius.circular(13),
        border: Border.all(color: AppColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            title,
            style: const TextStyle(
              color: AppColors.textDim,
              fontSize: 10.5,
              fontWeight: FontWeight.w700,
              letterSpacing: 1.6,
            ),
          ),
          if (hint != null) ...[
            const SizedBox(height: 6),
            Text(
              hint,
              style: const TextStyle(
                color: AppColors.textFaint,
                fontSize: 11.5,
                height: 1.4,
              ),
            ),
          ],
          const SizedBox(height: 11),
          ...children,
        ],
      ),
    );
  }

  Widget _buildModelCard(AssistantStore s) {
    final list = List<ModelInfo>.from(s.models);
    if (s.model.isNotEmpty && !list.any((m) => m.name == s.model)) {
      list.insert(
        0,
        ModelInfo(
          name: s.model,
          provider: s.model.startsWith('api:') ? 'api' : 'ollama',
          id: s.model.startsWith('api:') ? s.model.substring(4) : '',
        ),
      );
    }
    return _card(
      title: 'МОДЕЛЬ',
      hint: 'Активная модель для ответов и вызова инструментов. '
          'У каждой модели показан максимальный контекст; установленные модели '
          'Ollama можно удалить. Модели внешнего API помечены значком API.',
      children: [
        Row(
          children: [
            const Expanded(
              child: Text(
                'Список установленных и подключённых моделей',
                style: TextStyle(color: AppColors.textDim, fontSize: 12),
              ),
            ),
            _SmallButton(
              label: s.modelsLoading ? 'Обновляю…' : 'Обновить',
              icon: Icons.refresh_rounded,
              onTap: s.modelsLoading ? null : s.refreshModels,
            ),
          ],
        ),
        const SizedBox(height: 9),
        if (list.isEmpty)
          const Padding(
            padding: EdgeInsets.symmetric(vertical: 10),
            child: Text(
              'Модели не найдены. Проверьте Ollama или подключите API.',
              style: TextStyle(color: AppColors.textFaint, fontSize: 12),
            ),
          )
        else
          Container(
            decoration: BoxDecoration(
              color: AppColors.bg,
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: AppColors.borderSoft),
            ),
            child: Column(
              children: [
                for (var i = 0; i < list.length; i++) ...[
                  if (i > 0)
                    const Divider(height: 1, color: AppColors.borderSoft),
                  _ModelRow(
                    model: list[i],
                    selected: list[i].name == s.model,
                    busy: _busyModel == list[i].name ||
                        _deletingModel == list[i].name,
                    onTap: () => _selectModel(list[i].name),
                    onDelete: () => _deleteModel(list[i].name),
                  ),
                ],
              ],
            ),
          ),
        if (_modelStatus != null) ...[
          const SizedBox(height: 9),
          Text(
            _modelStatus!,
            style: TextStyle(
              color: _modelError ? AppColors.textSoft : AppColors.textDim,
              fontSize: 11.5,
              height: 1.4,
            ),
          ),
        ],
        const SizedBox(height: 10),
        Row(
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text(
                    'Другие модели для установки:',
                    style: TextStyle(color: AppColors.textFaint, fontSize: 11.5),
                  ),
                  const SizedBox(height: 3),
                  _LinkText(
                    label: 'https://ollama.com/search',
                    onTap: _openOllamaSearch,
                  ),
                  if (_linkStatus != null) ...[
                    const SizedBox(height: 4),
                    Text(
                      _linkStatus!,
                      style: TextStyle(
                        color: _linkError ? AppColors.textSoft : AppColors.textFaint,
                        fontSize: 11,
                      ),
                    ),
                  ],
                ],
              ),
            ),
            _SmallButton(
              label: 'Открыть каталог',
              icon: Icons.open_in_new_rounded,
              onTap: _openOllamaSearch,
            ),
          ],
        ),
      ],
    );
  }

  Widget _buildContextCard(AssistantStore s) {
    final limit = s.activeModelContextLimit;
    final limitLabel = limit > 0
        ? '${_groupNum(limit)} токенов'
        : 'не указан API (допустимо до ${_groupNum(_kMaxContext)})';
    return _card(
      title: 'РАЗМЕР КОНТЕКСТА',
      hint: 'Сколько токенов истории и ответа может учитывать модель. '
          'Сейчас: ${_groupNum(s.contextMax)}. Активная модель: ${s.model.isEmpty ? '—' : s.model} · '
          'максимум: $limitLabel. Для локальных моделей передаётся в num_ctx, '
          'для внешнего API используется как предел отображения и обрезки истории.',
      children: [
        Row(
          children: [
            Expanded(
              child: TextField(
                controller: _contextCtrl,
                keyboardType: TextInputType.number,
                enabled: !_contextBusy,
                onSubmitted: (_) => _contextBusy ? null : _saveContext(),
                style: const TextStyle(
                  color: AppColors.text,
                  fontSize: 13,
                  fontFamily: kMonoFont,
                ),
                decoration: const InputDecoration(
                  hintText: '32768',
                  suffixText: 'токенов',
                ),
              ),
            ),
            const SizedBox(width: 9),
            _PrimaryButton(
              label: _contextBusy ? 'Сохраняю…' : 'Сохранить',
              busy: _contextBusy,
              onTap: _contextBusy ? null : _saveContext,
            ),
          ],
        ),
        const SizedBox(height: 8),
        Wrap(
          spacing: 6,
          runSpacing: 6,
          children: [
            for (final preset in const [
              4096,
              8192,
              16384,
              32768,
              65536,
              131072,
              262144,
              1000000,
              4000000,
            ])
              _SmallButton(
                label: _groupNum(preset),
                icon: Icons.tune_rounded,
                onTap: _contextBusy
                    ? null
                    : () => setState(() => _contextCtrl.text = '$preset'),
              ),
          ],
        ),
        if (_contextStatus != null) ...[
          const SizedBox(height: 9),
          Text(
            _contextStatus!,
            style: TextStyle(
              color: _contextError ? AppColors.textSoft : AppColors.textDim,
              fontSize: 11.5,
              height: 1.4,
            ),
          ),
        ],
      ],
    );
  }

  Widget _deviceDropdown({
    required String value,
    required List<AudioDevice> devices,
    required bool busy,
    required ValueChanged<String?> onChanged,
  }) {
    final items = <MapEntry<String, String>>[
      const MapEntry('', 'Система по умолчанию'),
    ];
    final seen = <String>{''};
    for (final d in devices) {
      if (seen.add(d.id)) {
        items.add(MapEntry(d.id, d.isDefault ? '${d.label} (по умолчанию)' : d.label));
      }
    }
    if (!seen.contains(value)) {
      items.add(MapEntry(value, '$value (недоступно)'));
    }
    return Container(
      height: 38,
      padding: const EdgeInsets.symmetric(horizontal: 10),
      decoration: BoxDecoration(
        color: AppColors.bg,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: AppColors.borderStrong),
      ),
      child: DropdownButtonHideUnderline(
        child: DropdownButton<String>(
          value: value,
          isExpanded: true,
          dropdownColor: AppColors.surfaceHigh,
          icon: const Icon(
            Icons.expand_more_rounded,
            size: 18,
            color: AppColors.textFaint,
          ),
          style: const TextStyle(color: AppColors.text, fontSize: 12),
          items: [
            for (final it in items)
              DropdownMenuItem<String>(
                value: it.key,
                child: Text(
                  it.value,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
              ),
          ],
          onChanged: busy ? null : onChanged,
        ),
      ),
    );
  }

  Widget _buildAudioCard(AssistantStore s) {
    final devs = s.audioDevices;
    return _card(
      title: 'ЗВУК: МИКРОФОН И ДИНАМИК',
      hint: 'Устройства PipeWire/PulseAudio. При смене микрофона захват '
          'перезапускается сразу; выбранный динамик используется для озвучки '
          'и сигнала «дзинь» при слове-активации.',
      children: [
        const Text(
          'Микрофон',
          style: TextStyle(color: AppColors.textDim, fontSize: 11.5),
        ),
        const SizedBox(height: 6),
        _deviceDropdown(
          value: s.inputDevice,
          devices: devs.inputs,
          busy: s.audioLoading,
          onChanged: (v) => _applyAudio(inputDevice: v ?? ''),
        ),
        const SizedBox(height: 11),
        const Text(
          'Устройство вывода звука',
          style: TextStyle(color: AppColors.textDim, fontSize: 11.5),
        ),
        const SizedBox(height: 6),
        _deviceDropdown(
          value: s.outputDevice,
          devices: devs.outputs,
          busy: s.audioLoading,
          onChanged: (v) => _applyAudio(outputDevice: v ?? ''),
        ),
        const SizedBox(height: 11),
        Row(
          children: [
            _SmallButton(
              label: s.audioLoading ? 'Обновляю…' : 'Обновить список',
              icon: Icons.refresh_rounded,
              onTap: s.audioLoading ? null : s.loadAudioDevices,
            ),
            const SizedBox(width: 8),
            _SmallButton(
              label: 'Проверить звук',
              icon: Icons.volume_up_outlined,
              onTap: s.audioLoading ? null : () => _applyAudio(test: true),
            ),
            const Spacer(),
            Text(
              'найдено: ${devs.inputs.length} / ${devs.outputs.length}',
              style: const TextStyle(
                color: AppColors.textGhost,
                fontSize: 10.5,
                fontFamily: kMonoFont,
              ),
            ),
          ],
        ),
        if (_audioStatus != null) ...[
          const SizedBox(height: 9),
          Text(
            _audioStatus!,
            style: TextStyle(
              color: _audioError ? AppColors.textSoft : AppColors.textDim,
              fontSize: 11.5,
              height: 1.4,
            ),
          ),
        ],
      ],
    );
  }

  Widget _buildApiCard(AssistantStore s) {
    final hasKey = s.provider.keySet || s.apiKeyHint.isNotEmpty;
    final mask = s.provider.apiKey.isNotEmpty ? s.provider.apiKey : s.apiKeyHint;
    return _card(
      title: 'ВНЕШНИЙ API (OPENAI-СОВМЕСТИМЫЙ)',
      hint: 'Базовый URL вида https://plusvibeapi.ru/v1 и API-ключ. '
          'Ключ хранится только в ~/.config/voice-assistant/settings.json '
          'с правами 600 и не показывается полностью.',
      children: [
        TextField(
          controller: _baseCtrl,
          style: const TextStyle(color: AppColors.text, fontSize: 13),
          decoration: const InputDecoration(
            hintText: 'https://plusvibeapi.ru/v1',
          ),
        ),
        const SizedBox(height: 9),
        Row(
          children: [
            Expanded(
              child: TextField(
                controller: _keyCtrl,
                obscureText: !_showKey,
                style: const TextStyle(color: AppColors.text, fontSize: 13),
                decoration: InputDecoration(
                  hintText: hasKey
                      ? 'ключ сохранён ($mask) — оставьте пустым, чтобы не менять'
                      : 'API-ключ (sk-...)',
                  suffixIcon: IconButton(
                    onPressed: () => setState(() => _showKey = !_showKey),
                    icon: Icon(
                      _showKey
                          ? Icons.visibility_off_outlined
                          : Icons.visibility_outlined,
                      size: 17,
                      color: AppColors.textFaint,
                    ),
                    tooltip: _showKey ? 'Скрыть ключ' : 'Показать ключ',
                  ),
                ),
              ),
            ),
            const SizedBox(width: 9),
            _PrimaryButton(
              label: _apiBusy ? 'Проверяю…' : 'Сохранить и проверить',
              busy: _apiBusy,
              onTap: _apiBusy ? null : _saveApi,
            ),
          ],
        ),
        if (s.provider.configured) ...[
          const SizedBox(height: 9),
          Row(
            children: [
              Container(
                width: 6,
                height: 6,
                decoration: const BoxDecoration(
                  color: AppColors.textSoft,
                  shape: BoxShape.circle,
                ),
              ),
              const SizedBox(width: 7),
              Expanded(
                child: Text(
                  'Подключено: ${s.provider.baseUrl}  ·  моделей API: '
                  '${s.models.where((m) => m.isApi).length}',
                  style: const TextStyle(
                    color: AppColors.textDim,
                    fontSize: 11,
                    fontFamily: kMonoFont,
                  ),
                ),
              ),
            ],
          ),
        ],
        if (_apiStatus != null) ...[
          const SizedBox(height: 9),
          Text(
            _apiStatus!,
            style: TextStyle(
              color: _apiError ? AppColors.textSoft : AppColors.textDim,
              fontSize: 11.5,
              height: 1.4,
            ),
          ),
        ],
      ],
    );
  }

  Widget _buildInstallCard(AssistantStore s) {
    final pull = s.pullProgress;
    final active = _installBusy ||
        (pull != null && !pull.done);
    return _card(
      title: 'УСТАНОВИТЬ МОДЕЛЬ',
      hint: 'Загрузка модели из библиотеки Ollama в фоне. '
          'Список доступных моделей — https://ollama.com/search.',
      children: [
        Row(
          children: [
            Expanded(
              child: TextField(
                controller: _installCtrl,
                style: const TextStyle(color: AppColors.text, fontSize: 13),
                onSubmitted: (_) => active ? null : _installModel(),
                decoration: const InputDecoration(
                  hintText: 'mimo-v2.6:9b',
                ),
              ),
            ),
            const SizedBox(width: 9),
            _PrimaryButton(
              label: active ? 'Загрузка…' : 'Установить',
              busy: active,
              onTap: active ? null : _installModel,
            ),
          ],
        ),
        if (pull != null) ...[
          const SizedBox(height: 11),
          Row(
            children: [
              Expanded(
                child: Text(
                  pull.model.isEmpty ? pull.status : '${pull.model}  ·  ${pull.status}',
                  style: TextStyle(
                    color: pull.done == true && pull.ok == false
                        ? AppColors.textSoft
                        : AppColors.textDim,
                    fontSize: 11.5,
                  ),
                ),
              ),
              if (pull.percent > 0)
                Text(
                  '${pull.percent}%',
                  style: const TextStyle(
                    color: AppColors.textFaint,
                    fontSize: 11,
                    fontFamily: kMonoFont,
                  ),
                ),
            ],
          ),
          const SizedBox(height: 7),
          ClipRRect(
            borderRadius: BorderRadius.circular(2),
            child: LinearProgressIndicator(
              value: pull.done == true
                  ? (pull.ok == true ? 1 : 0)
                  : (pull.percent > 0 ? pull.percent / 100 : null),
              minHeight: 4,
              backgroundColor: const Color(0xFF222222),
              valueColor: const AlwaysStoppedAnimation<Color>(AppColors.textDim),
            ),
          ),
        ],
      ],
    );
  }

  Widget _buildUploadCard() {
    final pct = _uploadTotal > 0 ? (100 * _uploadSent / _uploadTotal).round() : 0;
    return _card(
      title: 'ЗАГРУЗИТЬ МОДЕЛЬ (GGUF)',
      hint: 'Импорт локального .gguf-файла в Ollama. Для sharded-модели '
          'можно выбрать все части сразу.',
      children: [
        TextField(
          controller: _uploadNameCtrl,
          enabled: !_uploadBusy,
          style: const TextStyle(color: AppColors.text, fontSize: 13),
          decoration: const InputDecoration(
            hintText: 'Имя модели (необязательно, например my-model:latest)',
          ),
        ),
        const SizedBox(height: 9),
        Row(
          children: [
            Expanded(
              child: Text(
                _selectedFiles.isEmpty
                    ? 'Файлы не выбраны'
                    : _selectedFiles
                        .map((p) => p.split(Platform.pathSeparator).last)
                        .join(', '),
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(
                  color: AppColors.textFaint,
                  fontSize: 11.5,
                  fontFamily: kMonoFont,
                ),
              ),
            ),
            const SizedBox(width: 9),
            _SmallButton(
              label: 'Выбрать .gguf',
              icon: Icons.attach_file_rounded,
              onTap: _uploadBusy ? null : _pickFiles,
            ),
          ],
        ),
        const SizedBox(height: 9),
        Row(
          children: [
            _CheckBox(
              value: _uploadSelectActive,
              label: 'Сделать активной после импорта',
              onTap: _uploadBusy
                  ? null
                  : () => setState(() => _uploadSelectActive = !_uploadSelectActive),
            ),
            const Spacer(),
            _PrimaryButton(
              label: _uploadBusy ? 'Импорт…' : 'Импортировать',
              busy: _uploadBusy,
              onTap: (_uploadBusy || _selectedFiles.isEmpty) ? null : _upload,
            ),
          ],
        ),
        if (_uploadBusy || _uploadStatus != null) ...[
          const SizedBox(height: 10),
          if (_uploadBusy) ...[
            ClipRRect(
              borderRadius: BorderRadius.circular(2),
              child: LinearProgressIndicator(
                value: _uploadTotal > 0 ? _uploadSent / _uploadTotal : null,
                minHeight: 4,
                backgroundColor: const Color(0xFF222222),
                valueColor: const AlwaysStoppedAnimation<Color>(AppColors.textDim),
              ),
            ),
            const SizedBox(height: 6),
            if (_uploadTotal > 0)
              Align(
                alignment: Alignment.centerRight,
                child: Text(
                  '$pct%  ·  ${_fmtBytes(_uploadSent)} / ${_fmtBytes(_uploadTotal)}',
                  style: const TextStyle(
                    color: AppColors.textGhost,
                    fontSize: 10.5,
                    fontFamily: kMonoFont,
                  ),
                ),
              ),
          ],
          if (_uploadStatus != null)
            Padding(
              padding: const EdgeInsets.only(top: 4),
              child: Text(
                _uploadStatus!,
                style: TextStyle(
                  color: _uploadError ? AppColors.textSoft : AppColors.textDim,
                  fontSize: 11.5,
                ),
              ),
            ),
        ],
      ],
    );
  }
}

class _ModelRow extends StatefulWidget {
  final ModelInfo model;
  final bool selected;
  final bool busy;
  final VoidCallback onTap;
  final VoidCallback onDelete;

  const _ModelRow({
    required this.model,
    required this.selected,
    required this.busy,
    required this.onTap,
    required this.onDelete,
  });

  @override
  State<_ModelRow> createState() => _ModelRowState();
}

class _ModelRowState extends State<_ModelRow> {
  bool _hover = false;
  bool _confirmDelete = false;
  bool _deleteHover = false;

  @override
  void didUpdateWidget(covariant _ModelRow oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.model.name != widget.model.name) {
      _confirmDelete = false;
    }
  }

  Widget _deleteControl() {
    if (widget.model.isApi) return const SizedBox.shrink();
    if (_confirmDelete) {
      return Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          const Text(
            'Удалить?',
            style: TextStyle(color: AppColors.textDim, fontSize: 10.5),
          ),
          const SizedBox(width: 4),
          _InlineAction(
            label: 'Да',
            onTap: widget.busy
                ? null
                : () {
                    setState(() => _confirmDelete = false);
                    widget.onDelete();
                  },
          ),
          const SizedBox(width: 2),
          _InlineAction(
            label: 'Нет',
            onTap: () => setState(() => _confirmDelete = false),
          ),
        ],
      );
    }
    return Tooltip(
      message: 'Удалить модель',
      child: MouseRegion(
        cursor: SystemMouseCursors.click,
        onEnter: (_) => setState(() => _deleteHover = true),
        onExit: (_) => setState(() => _deleteHover = false),
        child: GestureDetector(
          onTap: widget.busy
              ? null
              : () => setState(() => _confirmDelete = true),
          behavior: HitTestBehavior.opaque,
          child: Padding(
            padding: const EdgeInsets.all(5),
            child: Icon(
              Icons.delete_outline_rounded,
              size: 15,
              color: _deleteHover ? AppColors.textSoft : AppColors.textFaint,
            ),
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final m = widget.model;
    final meta = <String>[];
    if (!m.isApi) {
      if (m.parameterSize.isNotEmpty) meta.add(m.parameterSize);
      if (m.size > 0) meta.add(_fmtBytes(m.size));
    }
    meta.add(
      m.contextLength > 0
          ? 'контекст ${_groupNum(m.contextLength)}'
          : 'контекст —',
    );
    return MouseRegion(
      cursor: SystemMouseCursors.click,
      onEnter: (_) => setState(() => _hover = true),
      onExit: (_) => setState(() => _hover = false),
      child: GestureDetector(
        onTap: widget.busy ? null : widget.onTap,
        behavior: HitTestBehavior.opaque,
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
          color: widget.selected
              ? AppColors.active
              : (_hover ? AppColors.surfaceHigh : Colors.transparent),
          child: Row(
            children: [
              Container(
                width: 18,
                height: 18,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  color: widget.selected ? AppColors.textSoft : Colors.transparent,
                  border: Border.all(
                    color: widget.selected
                        ? AppColors.textSoft
                        : AppColors.borderStrong,
                  ),
                ),
                child: widget.selected
                    ? const Icon(Icons.check_rounded, size: 12, color: AppColors.bg)
                    : null,
              ),
              const SizedBox(width: 11),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      m.label,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        color: widget.selected ? AppColors.text : AppColors.textSoft,
                        fontSize: 12.5,
                        fontWeight:
                            widget.selected ? FontWeight.w600 : FontWeight.w400,
                      ),
                    ),
                    if (meta.isNotEmpty) ...[
                      const SizedBox(height: 3),
                      Text(
                        meta.join('  ·  '),
                        style: const TextStyle(
                          color: AppColors.textFaint,
                          fontSize: 10.5,
                          fontFamily: kMonoFont,
                        ),
                      ),
                    ],
                  ],
                ),
              ),
              if (widget.busy)
                const Padding(
                  padding: EdgeInsets.symmetric(horizontal: 6),
                  child: SizedBox(
                    width: 12,
                    height: 12,
                    child: CircularProgressIndicator(strokeWidth: 1.4),
                  ),
                )
              else ...[
                _deleteControl(),
                if (m.isApi) ...[
                  const SizedBox(width: 4),
                  Container(
                    padding:
                        const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                    decoration: BoxDecoration(
                      borderRadius: BorderRadius.circular(4),
                      border: Border.all(color: AppColors.borderStrong),
                    ),
                    child: const Text(
                      'API',
                      style: TextStyle(
                        color: AppColors.textDim,
                        fontSize: 9.5,
                        fontWeight: FontWeight.w600,
                        letterSpacing: 0.6,
                      ),
                    ),
                  ),
                ],
              ],
            ],
          ),
        ),
      ),
    );
  }
}

class _InlineAction extends StatefulWidget {
  final String label;
  final VoidCallback? onTap;

  const _InlineAction({required this.label, this.onTap});

  @override
  State<_InlineAction> createState() => _InlineActionState();
}

class _InlineActionState extends State<_InlineAction> {
  bool _hover = false;

  @override
  Widget build(BuildContext context) {
    final enabled = widget.onTap != null;
    return MouseRegion(
      cursor: enabled ? SystemMouseCursors.click : SystemMouseCursors.basic,
      onEnter: (_) => setState(() => _hover = true),
      onExit: (_) => setState(() => _hover = false),
      child: GestureDetector(
        onTap: widget.onTap,
        behavior: HitTestBehavior.opaque,
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 3),
          decoration: BoxDecoration(
            color: enabled && _hover ? AppColors.hover : Colors.transparent,
            borderRadius: BorderRadius.circular(5),
            border: Border.all(color: AppColors.border),
          ),
          child: Text(
            widget.label,
            style: TextStyle(
              color: enabled ? AppColors.textSoft : AppColors.textGhost,
              fontSize: 10.5,
              fontWeight: FontWeight.w600,
            ),
          ),
        ),
      ),
    );
  }
}

class _PrimaryButton extends StatelessWidget {
  final String label;
  final bool busy;
  final VoidCallback? onTap;

  const _PrimaryButton({
    required this.label,
    this.busy = false,
    this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final enabled = onTap != null;
    return MouseRegion(
      cursor: enabled ? SystemMouseCursors.click : SystemMouseCursors.basic,
      child: GestureDetector(
        onTap: onTap,
        behavior: HitTestBehavior.opaque,
        child: Container(
          height: 38,
          padding: const EdgeInsets.symmetric(horizontal: 14),
          decoration: BoxDecoration(
            color: enabled ? const Color(0xFF2A2A2A) : const Color(0xFF1D1D1D),
            borderRadius: BorderRadius.circular(8),
            border: Border.all(
              color: enabled ? AppColors.borderStrong : AppColors.border,
            ),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (busy) ...[
                const SizedBox(
                  width: 12,
                  height: 12,
                  child: CircularProgressIndicator(strokeWidth: 1.4),
                ),
                const SizedBox(width: 8),
              ],
              Text(
                label,
                style: TextStyle(
                  color: enabled ? AppColors.text : AppColors.textFaint,
                  fontSize: 12,
                  fontWeight: FontWeight.w500,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _SmallButton extends StatelessWidget {
  final String label;
  final IconData icon;
  final VoidCallback? onTap;

  const _SmallButton({
    required this.label,
    required this.icon,
    this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final enabled = onTap != null;
    return MouseRegion(
      cursor: enabled ? SystemMouseCursors.click : SystemMouseCursors.basic,
      child: GestureDetector(
        onTap: onTap,
        behavior: HitTestBehavior.opaque,
        child: Container(
          height: 32,
          padding: const EdgeInsets.symmetric(horizontal: 10),
          decoration: BoxDecoration(
            color: AppColors.surfaceHigh,
            borderRadius: BorderRadius.circular(8),
            border: Border.all(color: AppColors.border),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(
                icon,
                size: 13,
                color: enabled ? AppColors.textDim : AppColors.textGhost,
              ),
              const SizedBox(width: 6),
              Text(
                label,
                style: TextStyle(
                  color: enabled ? AppColors.textSoft : AppColors.textFaint,
                  fontSize: 11.5,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _LinkText extends StatefulWidget {
  final String label;
  final VoidCallback onTap;

  const _LinkText({required this.label, required this.onTap});

  @override
  State<_LinkText> createState() => _LinkTextState();
}

class _LinkTextState extends State<_LinkText> {
  bool _hover = false;

  @override
  Widget build(BuildContext context) {
    return MouseRegion(
      cursor: SystemMouseCursors.click,
      onEnter: (_) => setState(() => _hover = true),
      onExit: (_) => setState(() => _hover = false),
      child: GestureDetector(
        onTap: widget.onTap,
        behavior: HitTestBehavior.opaque,
        child: Text(
          widget.label,
          style: TextStyle(
            color: _hover ? AppColors.text : AppColors.textDim,
            fontSize: 12,
            fontFamily: kMonoFont,
            decoration: TextDecoration.underline,
            decorationColor: _hover ? AppColors.text : AppColors.textFaint,
          ),
        ),
      ),
    );
  }
}

class _IconTap extends StatefulWidget {
  final IconData icon;
  final String tooltip;
  final VoidCallback onTap;

  const _IconTap({
    required this.icon,
    required this.tooltip,
    required this.onTap,
  });

  @override
  State<_IconTap> createState() => _IconTapState();
}

class _IconTapState extends State<_IconTap> {
  bool _hover = false;

  @override
  Widget build(BuildContext context) {
    return Tooltip(
      message: widget.tooltip,
      child: MouseRegion(
        cursor: SystemMouseCursors.click,
        onEnter: (_) => setState(() => _hover = true),
        onExit: (_) => setState(() => _hover = false),
        child: GestureDetector(
          onTap: widget.onTap,
          behavior: HitTestBehavior.opaque,
          child: Container(
            width: 32,
            height: 32,
            decoration: BoxDecoration(
              color: _hover ? AppColors.hover : Colors.transparent,
              borderRadius: BorderRadius.circular(8),
              border: Border.all(
                color: _hover ? AppColors.border : AppColors.borderSoft,
              ),
            ),
            child: Icon(
              widget.icon,
              size: 17,
              color: _hover ? AppColors.text : AppColors.textDim,
            ),
          ),
        ),
      ),
    );
  }
}

class _CheckBox extends StatelessWidget {
  final bool value;
  final String label;
  final VoidCallback? onTap;

  const _CheckBox({
    required this.value,
    required this.label,
    this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return MouseRegion(
      cursor: onTap != null ? SystemMouseCursors.click : SystemMouseCursors.basic,
      child: GestureDetector(
        onTap: onTap,
        behavior: HitTestBehavior.opaque,
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 16,
              height: 16,
              decoration: BoxDecoration(
                color: value ? AppColors.textSoft : Colors.transparent,
                borderRadius: BorderRadius.circular(4),
                border: Border.all(
                  color: value ? AppColors.textSoft : AppColors.borderStrong,
                ),
              ),
              child: value
                  ? const Icon(Icons.check_rounded, size: 11, color: AppColors.bg)
                  : null,
            ),
            const SizedBox(width: 7),
            Text(
              label,
              style: const TextStyle(color: AppColors.textDim, fontSize: 11.5),
            ),
          ],
        ),
      ),
    );
  }
}

String _fmtBytes(int bytes) {
  if (bytes <= 0) return '0 Б';
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  var v = bytes.toDouble();
  var i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  final s = v >= 100 || i == 0 ? v.toStringAsFixed(0) : v.toStringAsFixed(1);
  return '$s ${units[i]}';
}

String _groupNum(int value) {
  final s = value.abs().toString();
  final b = StringBuffer();
  for (var i = 0; i < s.length; i++) {
    if (i > 0 && (s.length - i) % 3 == 0) b.write(' ');
    b.write(s[i]);
  }
  return value < 0 ? '-${b.toString()}' : b.toString();
}

const int _kMinContext = 1024;
const int _kMaxContext = 4000000;
