import 'package:flutter/material.dart';

import '../store/assistant_store.dart';
import '../theme.dart';

/// Компактная панель размышлений: в свёрнутом виде занимает одну строку
/// с последними мыслями, подробности открываются по клику.
class ThoughtsPanel extends StatefulWidget {
  final AssistantStore store;

  const ThoughtsPanel({super.key, required this.store});

  @override
  State<ThoughtsPanel> createState() => _ThoughtsPanelState();
}

class _ThoughtsPanelState extends State<ThoughtsPanel> {
  final ScrollController _scroll = ScrollController();
  bool _expanded = false;
  bool _wasActive = false;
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

  String _preview(AssistantStore store, String? web, bool hasText, bool active) {
    if (hasText) {
      final normalized = store.thinking.replaceAll(RegExp(r'\s+'), ' ').trim();
      if (normalized.length <= 220) return normalized;
      return '…${normalized.substring(normalized.length - 220)}';
    }
    if (web != null && web.isNotEmpty) return 'Веб-поиск: $web';
    if (store.mode == 'searching') return 'Ищу в интернете…';
    if (active) return 'Модель размышляет над ответом…';
    return '';
  }

  @override
  Widget build(BuildContext context) {
    final store = widget.store;
    final hasText = store.thinking.trim().isNotEmpty;
    final web = store.webQuery?.trim();
    final hasWeb = web != null && web.isNotEmpty;
    final active = store.mode == 'thinking' || store.mode == 'searching';
    final show = store.thoughtsOpen && (hasText || hasWeb || active);
    if (!show) {
      _expanded = false;
      _wasActive = active;
      return const SizedBox.shrink();
    }
    if (_wasActive && !active) {
      _expanded = false;
    }
    _wasActive = active;
    if (!hasText && !hasWeb && !active) {
      _expanded = false;
    }
    if (_expanded) _autoScrollIfNeeded();

    final preview = _preview(store, web, hasText, active);
    return Padding(
      padding: const EdgeInsets.fromLTRB(24, 8, 24, 0),
      child: Container(
        width: double.infinity,
        decoration: BoxDecoration(
          color: AppColors.surface,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: AppColors.borderSoft),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            MouseRegion(
              cursor: SystemMouseCursors.click,
              child: GestureDetector(
                onTap: () => setState(() => _expanded = !_expanded),
                behavior: HitTestBehavior.opaque,
                child: Padding(
                  padding: const EdgeInsets.fromLTRB(12, 7, 9, 7),
                  child: Row(
                    children: [
                      const Icon(
                        Icons.blur_on_rounded,
                        size: 12,
                        color: AppColors.textFaint,
                      ),
                      const SizedBox(width: 6),
                      const Text(
                        'РАЗМЫШЛЕНИЯ',
                        style: TextStyle(
                          color: AppColors.textFaint,
                          fontSize: 9.5,
                          fontWeight: FontWeight.w600,
                          letterSpacing: 1.4,
                        ),
                      ),
                      if (active) ...[
                        const SizedBox(width: 8),
                        const SizedBox(
                          width: 9,
                          height: 9,
                          child: CircularProgressIndicator(strokeWidth: 1.3),
                        ),
                      ],
                      const SizedBox(width: 10),
                      Expanded(
                        child: _expanded
                            ? const SizedBox.shrink()
                            : Text(
                                preview,
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: const TextStyle(
                                  color: AppColors.textDim,
                                  fontSize: 11,
                                  height: 1.25,
                                ),
                              ),
                      ),
                      if (_expanded && hasText) ...[
                        const SizedBox(width: 8),
                        Text(
                          '${store.thinking.length} симв.',
                          style: const TextStyle(
                            color: AppColors.textGhost,
                            fontSize: 9.5,
                            fontFamily: kMonoFont,
                          ),
                        ),
                      ],
                      const SizedBox(width: 4),
                      Icon(
                        _expanded
                            ? Icons.expand_less_rounded
                            : Icons.expand_more_rounded,
                        size: 15,
                        color: AppColors.textFaint,
                      ),
                    ],
                  ),
                ),
              ),
            ),
            if (_expanded) ...[
              const Divider(height: 1, color: AppColors.borderSoft),
              ConstrainedBox(
                constraints: const BoxConstraints(maxHeight: 132),
                child: SingleChildScrollView(
                  controller: _scroll,
                  padding: const EdgeInsets.fromLTRB(12, 8, 12, 10),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      if (hasWeb)
                        Padding(
                          padding: EdgeInsets.only(bottom: hasText ? 7 : 0),
                          child: Row(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              const Padding(
                                padding: EdgeInsets.only(top: 2),
                                child: Icon(
                                  Icons.public_rounded,
                                  size: 11,
                                  color: AppColors.textDim,
                                ),
                              ),
                              const SizedBox(width: 6),
                              Expanded(
                                child: Text(
                                  'Веб-поиск: $web',
                                  style: const TextStyle(
                                    color: AppColors.textDim,
                                    fontSize: 11.5,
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
                            fontSize: 11.5,
                            height: 1.5,
                          ),
                        )
                      else if (active)
                        Text(
                          store.mode == 'searching'
                              ? 'Ищу в интернете…'
                              : 'Модель размышляет над ответом…',
                          style: const TextStyle(
                            color: AppColors.textFaint,
                            fontSize: 11.5,
                            fontStyle: FontStyle.italic,
                          ),
                        ),
                    ],
                  ),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
