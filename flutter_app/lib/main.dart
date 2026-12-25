import 'dart:async';
import 'dart:io' show ProcessSignal, exit;
import 'dart:ui' show AppExitResponse;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'store/assistant_store.dart';
import 'theme.dart';
import 'widgets/home_screen.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(const VoiceAssistantApp());
}

class VoiceAssistantApp extends StatefulWidget {
  const VoiceAssistantApp({super.key});

  @override
  State<VoiceAssistantApp> createState() => _VoiceAssistantAppState();
}

class _VoiceAssistantAppState extends State<VoiceAssistantApp>
    with WidgetsBindingObserver {
  late final AssistantStore _store;
  bool _settingsOpen = false;
  bool _rctrlDown = false;
  bool _rctrlCandidate = false;
  bool _quitting = false;
  StreamSubscription<ProcessSignal>? _sigTermSub;
  StreamSubscription<ProcessSignal>? _sigIntSub;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    HardwareKeyboard.instance.addHandler(_onKey);
    _store = AssistantStore();
    _store.init();
    _sigTermSub = ProcessSignal.sigterm.watch().listen(_onSignal);
    _sigIntSub = ProcessSignal.sigint.watch().listen(_onSignal);
  }

  Future<void> _onSignal(ProcessSignal signal) async {
    if (_quitting) return;
    _quitting = true;
    await _store.shutdown();
    exit(0);
  }

  @override
  void dispose() {
    _sigTermSub?.cancel();
    _sigIntSub?.cancel();
    HardwareKeyboard.instance.removeHandler(_onKey);
    WidgetsBinding.instance.removeObserver(this);
    _store.shutdown();
    _store.dispose();
    super.dispose();
  }

  @override
  Future<AppExitResponse> didRequestAppExit() async {
    if (!_quitting) {
      _quitting = true;
      await _store.shutdown();
    }
    return AppExitResponse.exit;
  }

  bool _onKey(KeyEvent event) {
    if (event is KeyDownEvent) {
      final key = event.logicalKey;
      if (key == LogicalKeyboardKey.escape) {
        if (_settingsOpen) {
          setState(() => _settingsOpen = false);
        } else {
          _store.stopOrToggle();
        }
        return true;
      }
      if (_rctrlDown) {
        _rctrlCandidate = false;
      }
      if (key == LogicalKeyboardKey.controlRight) {
        _rctrlDown = true;
        _rctrlCandidate = true;
        return false;
      }
      final ctrl = HardwareKeyboard.instance.isControlPressed;
      if (ctrl && key == LogicalKeyboardKey.keyR) {
        if (!_settingsOpen) {
          _store.newChat();
        }
        return true;
      }
    } else if (event is KeyUpEvent) {
      if (event.logicalKey == LogicalKeyboardKey.controlRight) {
        final trigger = _rctrlDown && _rctrlCandidate;
        _rctrlDown = false;
        _rctrlCandidate = false;
        if (trigger && !_settingsOpen) {
          _store.toggleRctrl();
        }
        return true;
      }
    }
    return false;
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Голосовой ассистент',
      debugShowCheckedModeBanner: false,
      theme: buildAppTheme(),
      home: HomeScreen(
        store: _store,
        settingsOpen: _settingsOpen,
        onOpenSettings: () => setState(() => _settingsOpen = true),
        onCloseSettings: () => setState(() => _settingsOpen = false),
      ),
    );
  }
}
