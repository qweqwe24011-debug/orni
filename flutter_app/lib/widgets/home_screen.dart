import 'package:flutter/material.dart';

import '../store/assistant_store.dart';
import '../theme.dart';
import 'chat_feed.dart';
import 'composer.dart';
import 'settings_dialog.dart';
import 'sidebar.dart';
import 'thoughts_panel.dart';
import 'top_bar.dart';

class HomeScreen extends StatelessWidget {
  final AssistantStore store;
  final bool settingsOpen;
  final VoidCallback onOpenSettings;
  final VoidCallback onCloseSettings;

  const HomeScreen({
    super.key,
    required this.store,
    required this.settingsOpen,
    required this.onOpenSettings,
    required this.onCloseSettings,
  });

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: store,
      builder: (context, _) {
        return Scaffold(
          backgroundColor: AppColors.bg,
          body: Stack(
            children: [
              Positioned.fill(
                child: store.connected
                    ? _buildConnected()
                    : _StartupScreen(store: store),
              ),
              if (settingsOpen && store.connected)
                Positioned.fill(
                  child: SettingsDialog(
                    store: store,
                    onClose: onCloseSettings,
                  ),
                ),
            ],
          ),
        );
      },
    );
  }

  Widget _buildConnected() {
    return Row(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Sidebar(store: store, onOpenSettings: onOpenSettings),
        Container(width: 1, color: AppColors.borderSoft),
        Expanded(
          child: Column(
            children: [
              TopBar(store: store, onOpenSettings: onOpenSettings),
              if (store.notice != null && store.notice!.trim().isNotEmpty)
                _NoticeBanner(
                  key: ValueKey('${store.noticeSeq}-${store.notice}'),
                  text: store.notice!,
                  onClose: store.dismissNotice,
                ),
              ThoughtsPanel(store: store),
              ChatFeed(store: store),
              Composer(store: store),
            ],
          ),
        ),
      ],
    );
  }
}

class _NoticeBanner extends StatelessWidget {
  final String text;
  final VoidCallback onClose;

  const _NoticeBanner({
    super.key,
    required this.text,
    required this.onClose,
  });

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.fromLTRB(24, 12, 24, 0),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(
        color: AppColors.surface,
        borderRadius: BorderRadius.circular(9),
        border: Border.all(color: AppColors.border),
      ),
      child: Row(
        children: [
          const Icon(
            Icons.info_outline_rounded,
            size: 14,
            color: AppColors.textDim,
          ),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              text,
              style: const TextStyle(
                color: AppColors.textDim,
                fontSize: 11.5,
                height: 1.35,
              ),
            ),
          ),
          const SizedBox(width: 6),
          InkWell(
            onTap: onClose,
            borderRadius: BorderRadius.circular(5),
            hoverColor: AppColors.hover,
            child: const Padding(
              padding: EdgeInsets.all(3),
              child: Icon(
                Icons.close_rounded,
                size: 13,
                color: AppColors.textFaint,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _StartupScreen extends StatelessWidget {
  final AssistantStore store;

  const _StartupScreen({required this.store});

  @override
  Widget build(BuildContext context) {
    final error = store.connectionError;
    return Center(
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 560),
        child: Padding(
          padding: const EdgeInsets.all(32),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 64,
                height: 64,
                decoration: BoxDecoration(
                  color: AppColors.surface,
                  borderRadius: BorderRadius.circular(18),
                  border: Border.all(color: AppColors.border),
                ),
                child: const Center(
                  child: SizedBox(
                    width: 26,
                    height: 26,
                    child: CustomPaint(painter: _StartupWavePainter()),
                  ),
                ),
              ),
              const SizedBox(height: 20),
              const Text(
                'ОРНИТ',
                style: TextStyle(
                  color: AppColors.text,
                  fontSize: 18,
                  fontWeight: FontWeight.w700,
                  letterSpacing: 4,
                ),
              ),
              const SizedBox(height: 8),
              Text(
                store.booting
                    ? 'Запускаю голосовой движок…'
                    : 'Не удалось подключиться к движку',
                style: const TextStyle(
                  color: AppColors.textDim,
                  fontSize: 13,
                ),
              ),
              if (store.booting) ...[
                const SizedBox(height: 22),
                const SizedBox(
                  width: 20,
                  height: 20,
                  child: CircularProgressIndicator(strokeWidth: 1.8),
                ),
              ] else ...[
                if (error != null && error.trim().isNotEmpty) ...[
                  const SizedBox(height: 16),
                  Container(
                    width: double.infinity,
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: AppColors.surface,
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(color: AppColors.border),
                    ),
                    child: SelectableText(
                      error,
                      style: const TextStyle(
                        color: AppColors.textDim,
                        fontSize: 11.5,
                        height: 1.5,
                        fontFamily: kMonoFont,
                      ),
                    ),
                  ),
                ],
                const SizedBox(height: 18),
                GestureDetector(
                  onTap: store.retryConnect,
                  child: Container(
                    height: 38,
                    padding: const EdgeInsets.symmetric(horizontal: 18),
                    decoration: BoxDecoration(
                      color: const Color(0xFF282828),
                      borderRadius: BorderRadius.circular(9),
                      border: Border.all(color: AppColors.borderStrong),
                    ),
                    child: const Center(
                      child: Text(
                        'Повторить подключение',
                        style: TextStyle(
                          color: AppColors.text,
                          fontSize: 12.5,
                          fontWeight: FontWeight.w500,
                        ),
                      ),
                    ),
                  ),
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}

class _StartupWavePainter extends CustomPainter {
  const _StartupWavePainter();

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = AppColors.textSoft
      ..strokeWidth = 2.2
      ..strokeCap = StrokeCap.round;
    final heights = [8.0, 17.0, 26.0, 14.0, 21.0, 10.0];
    final gap = size.width / heights.length;
    for (var i = 0; i < heights.length; i++) {
      final x = gap * i + gap / 2;
      final h = heights[i] * (size.height / 26.0);
      canvas.drawLine(
        Offset(x, size.height / 2 - h / 2),
        Offset(x, size.height / 2 + h / 2),
        paint,
      );
    }
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}
