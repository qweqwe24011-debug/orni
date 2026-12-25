import 'package:flutter/material.dart';

import '../store/assistant_store.dart';
import '../theme.dart';

class TopBar extends StatelessWidget {
  final AssistantStore store;
  final VoidCallback onOpenSettings;

  const TopBar({
    super.key,
    required this.store,
    required this.onOpenSettings,
  });

  String get _title {
    for (final c in store.chats) {
      if (c.id == store.activeChatId && c.title.trim().isNotEmpty) {
        return c.title;
      }
    }
    return 'Новый диалог';
  }

  String get _subtitle {
    final provider = store.model.startsWith('api:') ? 'внешний API' : 'Ollama';
    return '$provider  ·  контекст ${(store.contextUsed / (store.contextMax == 0 ? 1 : store.contextMax) * 100).round()}%';
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      height: 64,
      padding: const EdgeInsets.symmetric(horizontal: 24),
      decoration: const BoxDecoration(
        border: Border(bottom: BorderSide(color: AppColors.borderSoft, width: 1)),
      ),
      child: Row(
        children: [
          Expanded(
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  _title,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    color: AppColors.text,
                    fontSize: 14.5,
                    fontWeight: FontWeight.w600,
                    height: 1.2,
                  ),
                ),
                const SizedBox(height: 3),
                Text(
                  _subtitle,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    color: AppColors.textFaint,
                    fontSize: 10.5,
                    letterSpacing: 0.2,
                  ),
                ),
              ],
            ),
          ),
          _PillToggle(
            icon: Icons.blur_on_rounded,
            label: 'Мысли',
            active: store.thoughtsOpen,
            tooltip: 'Показывать размышления модели',
            onTap: store.toggleThoughts,
          ),
          const SizedBox(width: 7),
          _PillToggle(
            icon: store.ttsEnabled
                ? Icons.volume_up_rounded
                : Icons.volume_off_rounded,
            label: 'Озвучка',
            active: store.ttsEnabled,
            tooltip: 'Озвучивать ответы голосом Ирины',
            onTap: () => store.setTts(!store.ttsEnabled),
          ),
          const SizedBox(width: 7),
          _PillToggle(
            icon: Icons.public_rounded,
            label: 'Веб',
            active: store.webEnabled,
            tooltip: store.webAvailable
                ? 'Разрешить модели искать в интернете'
                : 'Веб-поиск недоступен: не найден web-search-plus-mcp',
            onTap: () => store.setWeb(!store.webEnabled),
          ),
          const SizedBox(width: 12),
          _IconButton(
            icon: Icons.tune_rounded,
            tooltip: 'Настройки',
            onTap: onOpenSettings,
          ),
        ],
      ),
    );
  }
}

class _PillToggle extends StatefulWidget {
  final IconData icon;
  final String label;
  final bool active;
  final String tooltip;
  final VoidCallback onTap;

  const _PillToggle({
    required this.icon,
    required this.label,
    required this.active,
    required this.tooltip,
    required this.onTap,
  });

  @override
  State<_PillToggle> createState() => _PillToggleState();
}

class _PillToggleState extends State<_PillToggle> {
  bool _hover = false;

  @override
  Widget build(BuildContext context) {
    final active = widget.active;
    return Tooltip(
      message: widget.tooltip,
      child: MouseRegion(
        cursor: SystemMouseCursors.click,
        onEnter: (_) => setState(() => _hover = true),
        onExit: (_) => setState(() => _hover = false),
        child: GestureDetector(
          onTap: widget.onTap,
          behavior: HitTestBehavior.opaque,
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 150),
            height: 32,
            padding: const EdgeInsets.symmetric(horizontal: 11),
            decoration: BoxDecoration(
              color: active
                  ? AppColors.active
                  : (_hover ? AppColors.surfaceHigh : Colors.transparent),
              borderRadius: BorderRadius.circular(9),
              border: Border.all(
                color: active
                    ? AppColors.borderStrong
                    : (_hover ? AppColors.border : AppColors.borderSoft),
              ),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(
                  widget.icon,
                  size: 14,
                  color: active ? AppColors.text : AppColors.textFaint,
                ),
                const SizedBox(width: 6),
                Text(
                  widget.label,
                  style: TextStyle(
                    color: active ? AppColors.textSoft : AppColors.textFaint,
                    fontSize: 11.5,
                    fontWeight: active ? FontWeight.w600 : FontWeight.w400,
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _IconButton extends StatefulWidget {
  final IconData icon;
  final String tooltip;
  final VoidCallback onTap;

  const _IconButton({
    required this.icon,
    required this.tooltip,
    required this.onTap,
  });

  @override
  State<_IconButton> createState() => _IconButtonState();
}

class _IconButtonState extends State<_IconButton> {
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
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 140),
            width: 34,
            height: 34,
            decoration: BoxDecoration(
              color: _hover ? AppColors.hover : Colors.transparent,
              borderRadius: BorderRadius.circular(9),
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
