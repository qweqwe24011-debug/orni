import 'package:flutter/material.dart';

import '../store/assistant_store.dart';
import '../theme.dart';

class ThoughtsPanel extends StatefulWidget {
  final AssistantStore store;

  const ThoughtsPanel({super.key, required this.store});

  @override
  State<ThoughtsPanel> createState() => _ThoughtsPanelState();
}

class _ThoughtsPanelState extends State<ThoughtsPanel> {
  final ScrollController _scroll = ScrollController();
  String _lastThinking = '';

  @override
  void dispose() {
    _scroll.dispose();
    super.dispose();
  }

  void _autoScrollIfNeeded() {
    if (_lastThinking == widget.store.thinking) return;
    _lastThinking = widget.store.thinking;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || !_scroll.hasClients) return;
      _scroll.animateTo(
        _scroll.position.maxScrollExtent,
        duration: const Duration(milliseconds: 160),
        curve: Curves.easeOut,
      );
    });
  }

  @override
  Widget build(BuildContext context) {
    final store = widget.store;
    final hasText = store.thinking.trim().isNotEmpty;
    final web = store.webQuery?.trim();
    final show = store.thoughtsOpen &&
        (hasText ||
            (web != null && web.isNotEmpty) ||
            store.mode == 'thinking' ||
            store.mode == 'searching');
    if (!show) return const SizedBox.shrink();
    _autoScrollIfNeeded();
    final isLive = store.mode == 'thinking' || store.mode == 'searching';

    return Padding(
      padding: const EdgeInsets.fromLTRB(24, 14, 24, 0),
      child: Container(
        width: double.infinity,
        decoration: BoxDecoration(
          color: AppColors.surface,
          borderRadius: BorderRadius.circular(13),
          border: Border.all(color: AppColors.borderSoft),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(14, 9, 12, 8),
              child: Row(
                children: [
                  const Icon(
                    Icons.blur_on_rounded,
                    size: 13,
                    color: AppColors.textFaint,
                  ),
                  const SizedBox(width: 7),
                  const Text(
                    'РАЗМЫШЛЕНИЯ',
                    style: TextStyle(
                      color: AppColors.textFaint,
                      fontSize: 10,
                      fontWeight: FontWeight.w600,
                      letterSpacing: 1.5,
                    ),
                  ),
                  if (isLive) ...[
                    const SizedBox(width: 10),
                    const SizedBox(
                      width: 10,
                      height: 10,
                      child: CircularProgressIndicator(strokeWidth: 1.4),
                    ),
                  ],
                  const Spacer(),
                  if (hasText)
                    Text(
                      '${store.thinking.length} симв.',
                      style: const TextStyle(
                        color: AppColors.textGhost,
                        fontSize: 10,
                        fontFamily: kMonoFont,
                      ),
                    ),
                ],
              ),
            ),
            const Divider(height: 1, color: AppColors.borderSoft),
            ConstrainedBox(
              constraints: const BoxConstraints(maxHeight: 148),
              child: SingleChildScrollView(
                controller: _scroll,
                padding: const EdgeInsets.fromLTRB(14, 10, 14, 12),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    if (web != null && web.isNotEmpty)
                      Padding(
                        padding: EdgeInsets.only(bottom: hasText ? 8 : 0),
                        child: Row(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            const Padding(
                              padding: EdgeInsets.only(top: 2),
                              child: Icon(
                                Icons.public_rounded,
                                size: 12,
                                color: AppColors.textDim,
                              ),
                            ),
                            const SizedBox(width: 7),
                            Expanded(
                              child: Text(
                                'Веб-поиск: $web',
                                style: const TextStyle(
                                  color: AppColors.textDim,
                                  fontSize: 12,
                                  fontFamily: kMonoFont,
                                  height: 1.45,
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                    if (hasText)
                      SelectableText(
                        store.thinking,
                        style: const TextStyle(
                          color: AppColors.textDim,
                          fontSize: 12,
                          height: 1.55,
                        ),
                      )
                    else if (store.mode == 'thinking')
                      const Text(
                        'Модель размышляет над ответом…',
                        style: TextStyle(
                          color: AppColors.textFaint,
                          fontSize: 12,
                          fontStyle: FontStyle.italic,
                        ),
                      ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
