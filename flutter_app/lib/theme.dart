import 'package:flutter/material.dart';

/// Строго монохромная палитра: R = G = B для каждого цвета.
class AppColors {
  static const bg = Color(0xFF0C0C0C);
  static const sidebar = Color(0xFF101010);
  static const surface = Color(0xFF151515);
  static const surfaceHigh = Color(0xFF1B1B1B);
  static const hover = Color(0xFF202020);
  static const active = Color(0xFF262626);
  static const border = Color(0xFF282828);
  static const borderSoft = Color(0xFF1F1F1F);
  static const borderStrong = Color(0xFF3C3C3C);
  static const text = Color(0xFFF0F0F0);
  static const textSoft = Color(0xFFC8C8C8);
  static const textDim = Color(0xFF909090);
  static const textFaint = Color(0xFF676767);
  static const textGhost = Color(0xFF4A4A4A);
  static const bubble = Color(0xFF1A1A1A);
  static const codeBg = Color(0xFF121212);
}

const kMonoFont = 'DejaVu Sans Mono';

ThemeData buildAppTheme() {
  const scheme = ColorScheme.dark(
    primary: AppColors.text,
    onPrimary: AppColors.bg,
    secondary: AppColors.textDim,
    onSecondary: AppColors.bg,
    surface: AppColors.surface,
    onSurface: AppColors.text,
    error: AppColors.textSoft,
    onError: AppColors.bg,
    outline: AppColors.border,
  );
  return ThemeData(
    brightness: Brightness.dark,
    useMaterial3: true,
    colorScheme: scheme,
    scaffoldBackgroundColor: AppColors.bg,
    canvasColor: AppColors.bg,
    fontFamily: 'Noto Sans',
    fontFamilyFallback: const ['DejaVu Sans', 'Liberation Sans', 'sans-serif'],
    splashFactory: NoSplash.splashFactory,
    highlightColor: Colors.transparent,
    hoverColor: AppColors.hover,
    focusColor: AppColors.active,
    dividerColor: AppColors.border,
    visualDensity: VisualDensity.compact,
    textSelectionTheme: const TextSelectionThemeData(
      cursorColor: AppColors.textSoft,
      selectionColor: Color(0xFF3A3A3A),
      selectionHandleColor: AppColors.textSoft,
    ),
    tooltipTheme: TooltipThemeData(
      waitDuration: const Duration(milliseconds: 500),
      decoration: BoxDecoration(
        color: AppColors.surfaceHigh,
        borderRadius: BorderRadius.circular(6),
        border: Border.all(color: AppColors.borderStrong),
      ),
      textStyle: const TextStyle(
        color: AppColors.textSoft,
        fontSize: 12,
      ),
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 6),
    ),
    scrollbarTheme: ScrollbarThemeData(
      thumbColor: WidgetStateProperty.all(const Color(0xFF333333)),
      trackColor: WidgetStateProperty.all(Colors.transparent),
      thickness: WidgetStateProperty.all(6),
      radius: const Radius.circular(3),
      thumbVisibility: WidgetStateProperty.all(false),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: AppColors.surface,
      isDense: true,
      hintStyle: const TextStyle(color: AppColors.textFaint, fontSize: 13),
      labelStyle: const TextStyle(color: AppColors.textDim, fontSize: 13),
      contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(8),
        borderSide: const BorderSide(color: AppColors.border),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(8),
        borderSide: const BorderSide(color: AppColors.borderStrong),
      ),
      errorBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(8),
        borderSide: const BorderSide(color: AppColors.textDim),
      ),
      focusedErrorBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(8),
        borderSide: const BorderSide(color: AppColors.textSoft),
      ),
    ),
    progressIndicatorTheme: const ProgressIndicatorThemeData(
      color: AppColors.textSoft,
      linearTrackColor: Color(0xFF232323),
      circularTrackColor: Color(0xFF232323),
    ),
  );
}
