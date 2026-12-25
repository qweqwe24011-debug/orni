import 'package:flutter/material.dart';

import '../store/assistant_store.dart';
import '../theme.dart';
import 'record_button.dart';

class Composer extends StatefulWidget {
  final AssistantStore store;

  const Composer({super.key, required this.store});

  @override
  State<Composer> createState() => _ComposerState();
}

class _ComposerState extends State<Composer> {
  final TextEditingController _text = TextEditingController();
  final FocusNode _focus = FocusNode();
  bool _sendHover = false;

  @override
  void dispose() {
    _text.dispose();
    _focus.dispose();
    super.dispose();
  }

  void _send() {
    final t = _text.text.trim();
    if (t.isEmpty) return;
    _text.clear();
    _focus.unfocus();
    widget.store.sendText(t);
  }

  @override
  Widget build(BuildContext context) {
    final store = widget.store;
    return Container(
      decoration: const BoxDecoration(
        color: AppColors.sidebar,
        border: Border(top: BorderSide(color: AppColors.borderSoft, width: 1)),
      ),
      padding: const EdgeInsets.fromLTRB(24, 10, 24, 12),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          SizedBox(
            height: 24,
            child: _StatusLine(store: store),
          ),
          const SizedBox(height: 2),
          Row(
            children: [
              Expanded(
                child: Align(
                  alignment: Alignment.centerRight,
                  child: Padding(
                    padding: const EdgeInsets.only(right: 18),
                    child: Text(
                      'Esc — остановить',
                      textAlign: TextAlign.right,
                      style: TextStyle(
                        color: AppColors.textFaint,
                        fontSize: 10.5,
                        fontFamily: kMonoFont,
                      ),
                    ),
                  ),
                ),
              ),
              RecordButton(
                mode: store.mode,
                speaking: store.speaking,
                onTap: store.toggle,
              ),
              Expanded(
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: Padding(
                    padding: const EdgeInsets.only(left: 18),
                    child: Text(
                      'Правый Ctrl — запись',
                      style: TextStyle(
                        color: AppColors.textFaint,
                        fontSize: 10.5,
                        fontFamily: kMonoFont,
                      ),
                    ),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 600),
            child: SizedBox(
              height: 36,
              child: TextField(
                controller: _text,
                focusNode: _focus,
                style: const TextStyle(
                  color: AppColors.text,
                  fontSize: 13,
                ),
                cursorColor: AppColors.textSoft,
                textInputAction: TextInputAction.send,
                onSubmitted: (_) => _send(),
                decoration: InputDecoration(
                  hintText: 'Написать текстом…',
                  hintStyle: const TextStyle(
                    color: AppColors.textGhost,
                    fontSize: 12.5,
                  ),
                  filled: true,
                  fillColor: AppColors.surface,
                  contentPadding: const EdgeInsets.only(left: 14, right: 6),
                  enabledBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(18),
                    borderSide: const BorderSide(color: AppColors.border),
                  ),
                  focusedBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(18),
                    borderSide: const BorderSide(color: AppColors.borderStrong),
                  ),
                  suffixIcon: Tooltip(
                    message: 'Отправить (Enter)',
                    child: MouseRegion(
                      cursor: SystemMouseCursors.click,
                      onEnter: (_) => setState(() => _sendHover = true),
                      onExit: (_) => setState(() => _sendHover = false),
                      child: GestureDetector(
                        onTap: _send,
                        behavior: HitTestBehavior.opaque,
                        child: Padding(
                          padding: const EdgeInsets.all(8),
                          child: Icon(
                            Icons.arrow_upward_rounded,
                            size: 17,
                            color: _sendHover
                                ? AppColors.text
                                : AppColors.textDim,
                          ),
                        ),
                      ),
                    ),
                  ),
                  suffixIconConstraints: const BoxConstraints(
                    minWidth: 36,
                    minHeight: 36,
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _StatusLine extends StatelessWidget {
  final AssistantStore store;

  const _StatusLine({required this.store});

  @override
  Widget build(BuildContext context) {
    if (store.errorMessage != null && store.errorMessage!.trim().isNotEmpty) {
      return Row(
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          const Icon(
            Icons.error_outline_rounded,
            size: 14,
            color: AppColors.textSoft,
          ),
          const SizedBox(width: 7),
          Flexible(
            child: Text(
              store.errorMessage!,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(
                color: AppColors.textSoft,
                fontSize: 12,
              ),
            ),
          ),
          const SizedBox(width: 4),
          _MiniIconButton(
            icon: Icons.close_rounded,
            tooltip: 'Скрыть',
            onTap: store.dismissError,
          ),
        ],
      );
    }
    if (store.toolLabel != null && store.toolLabel!.trim().isNotEmpty) {
      return Row(
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          const SizedBox(
            width: 11,
            height: 11,
            child: CircularProgressIndicator(strokeWidth: 1.4),
          ),
          const SizedBox(width: 8),
          Flexible(
            child: Text(
              store.toolLabel!,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(
                color: AppColors.textDim,
                fontSize: 12,
              ),
            ),
          ),
        ],
      );
    }
    final busy = store.mode != 'idle' || store.speaking;
    return Row(
      mainAxisAlignment: MainAxisAlignment.center,
      children: [
        if (busy)
          const SizedBox(
            width: 11,
            height: 11,
            child: CircularProgressIndicator(strokeWidth: 1.4),
          )
        else
          Container(
            width: 6,
            height: 6,
            decoration: const BoxDecoration(
              color: AppColors.textDim,
              shape: BoxShape.circle,
            ),
          ),
        const SizedBox(width: 8),
        Flexible(
          child: Text(
            store.caption,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(
              color: busy ? AppColors.textSoft : AppColors.textDim,
              fontSize: 12,
              fontWeight: busy ? FontWeight.w500 : FontWeight.w400,
            ),
          ),
        ),
      ],
    );
  }
}

class _MiniIconButton extends StatelessWidget {
  final IconData icon;
  final String tooltip;
  final VoidCallback onTap;

  const _MiniIconButton({
    required this.icon,
    required this.tooltip,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return Tooltip(
      message: tooltip,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(5),
        hoverColor: AppColors.hover,
        child: Padding(
          padding: const EdgeInsets.all(3),
          child: Icon(icon, size: 13, color: AppColors.textFaint),
        ),
      ),
    );
  }
}
