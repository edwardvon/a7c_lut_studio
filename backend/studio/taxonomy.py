"""Look 受控词表与写入规范化。

规范键约定：``<brand>.<family>[.<variant>]``，全小写 ASCII。
品牌/族/标签/特征/用途均落在 ``taxonomy_terms``，中文名与常见写法只作为别名，
导入或入库时统一归并到规范键，避免同一滤镜出现多套名称。
"""
from __future__ import annotations

import re
import unicodedata

SOURCE_FORMS = ("cube", "dcp", "bin_fit", "look_tune", "bin")


def _term(facet: str, term: str, label_en: str, label_zh: str = "",
          aliases: list[str] | None = None, description: str = "",
          traits: dict | None = None, sort_order: int = 0) -> dict:
    return {
        "facet": facet,
        "term": term,
        "label_en": label_en,
        "label_zh": label_zh or label_en,
        "aliases": list(aliases or []),
        "description": description,
        "traits": traits or {},
        "sort_order": sort_order,
    }


_SEED_TERMS: list[dict] = [
    # ---------------- 品牌 ----------------
    _term("brand", "fujifilm", "Fujifilm", "富士", ["Fuji", "富士胶片"], sort_order=1),
    _term("brand", "sony", "Sony", "索尼",
          ["Sony Alpha", "ZV-1M2", "ZV1M2", "ZV-E10", "ZVE10"], sort_order=2),
    _term("brand", "hasselblad", "Hasselblad", "哈苏", ["Hassy"], sort_order=3),
    _term("brand", "ricoh", "Ricoh", "理光",
          ["Ricoh GR", "Ricoh", "GR4", "GRIII", "GR III", "GR II"], sort_order=4),
    _term("brand", "kodak", "Kodak", "柯达", [], sort_order=5),
    _term("brand", "leica", "Leica", "徕卡", [], sort_order=6),
    _term("brand", "ilford", "Ilford", "依尔福", ["Ilford Photo"], sort_order=7),
    _term("brand", "other", "Other", "其他", ["unknown", "unclassified"], sort_order=99),

    # ---------------- 富士胶片模拟 ----------------
    _term("family", "fujifilm.provia", "Fujifilm Provia", "富士 Provia / 标准",
          ["Provia", "Provia Std", "ST", "Fujifilm ST", "Fuji ST", "标准"],
          "富士标准胶片模拟，自然中性的色彩与反差。",
          {"summary": "自然中性、色彩准确、反差适中",
           "traits": ["neutral_color", "moderate_contrast", "natural_skin"],
           "avoid": ["明显偏色", "过度饱和", "肤色蜡黄或发灰"]}, 1),
    _term("family", "fujifilm.velvia", "Fujifilm Velvia", "富士 Velvia / 鲜艳",
          ["Velvia", "Vivid", "鲜艳", "VV"],
          "高饱和高反差的风光胶片模拟，红绿蓝更浓烈。",
          {"summary": "高饱和、高反差、蓝绿浓郁",
           "traits": ["high_saturation", "high_contrast", "vivid_green_blue", "deep_shadow"],
           "avoid": ["低饱和灰雾", "肤色过橙失真", "高光完全死白"]}, 2),
    _term("family", "fujifilm.astia", "Fujifilm Astia", "富士 Astia / 柔和",
          ["Astia", "Soft", "柔和"],
          "柔和人像胶片模拟，反差与饱和低于 Velvia，肤色柔和。",
          {"summary": "柔和反差、自然肤色、适中饱和",
           "traits": ["soft_contrast", "gentle_skin", "moderate_saturation"],
           "avoid": ["过硬反差", "肤色偏红偏橙", "暗部死黑"]}, 3),
    _term("family", "fujifilm.classic_chrome", "Fujifilm Classic Chrome", "富士经典正片",
          ["Classic Chrome", "ClassicChrome", "经典正片", "CC", "Fuji CC"],
          "纪录片风格正片，低饱和、偏冷阴影与克制色彩。",
          {"summary": "低到中饱和、克制色彩、略冷阴影、稳重反差",
           "traits": ["muted_saturation", "cool_shadow", "restrained_color", "moderate_contrast"],
           "avoid": ["过度鲜艳", "肤色洋红", "高光溢出"]}, 4),
    _term("family", "fujifilm.classic_negative", "Fujifilm Classic Negative", "富士经典负片",
          ["Classic Negative", "ClassicNeg", "经典负片", "富士NC", "富士NC滤镜", "Fuji NC",
           "Fujifilm NC", "NC", "FUJIFILM NC"],
          "超高反差负片风格：绿色偏青、红色偏橙、阴影偏冷，肤色克制。",
          {"summary": "高反差、绿色偏青、红色偏橙、阴影偏冷、复古负片感",
           "traits": ["high_contrast", "green_cyan_shift", "orange_red_shift", "cool_shadow",
                      "restrained_skin", "film_grain_like_tone"],
           "avoid": ["色彩平淡无反差", "绿色发黄", "肤色过红过橙", "暗部死黑"]}, 5),
    _term("family", "fujifilm.nostalgic_negative", "Fujifilm Nostalgic Neg", "富士怀旧负片",
          ["Nostalgic Neg", "NostalgicNeg", "Nostalgic Negative", "怀旧负片", "NN"],
          "怀旧负片风格，暖调高光、柔和阴影、琥珀色偏。",
          {"summary": "暖调高光、复古琥珀色、柔和过渡、适度低饱和",
           "traits": ["warm_highlight", "amber_tone", "soft_rolloff", "nostalgic_fade"],
           "avoid": ["冷硬高光", "过度饱和", "肤色发灰"]}, 6),
    _term("family", "fujifilm.pro_neg_hi", "Fujifilm Pro Neg Hi", "富士 Pro Neg Hi",
          ["Pro Neg Hi", "ProNegHi", "Pro Neg Hi", "专业负片Hi"],
          "专业负片高反差版本，适合人像与街拍。",
          {"summary": "专业负片、较高反差、自然肤色、适度饱和",
           "traits": ["professional_negative", "moderate_high_contrast", "natural_skin"],
           "avoid": ["过度夸张", "肤色偏绿", "暗部死黑"]}, 7),
    _term("family", "fujifilm.pro_neg_std", "Fujifilm Pro Neg Std", "富士 Pro Neg Std",
          ["Pro Neg Std", "ProNegStd", "Pro Neg Standard", "专业负片Std"],
          "专业负片标准版本，低反差柔和影调。",
          {"summary": "低反差、柔和影调、自然色彩",
           "traits": ["soft_contrast", "natural_color", "gentle_skin"],
           "avoid": ["反差过硬", "颜色过艳", "灰雾过重"]}, 8),
    _term("family", "fujifilm.eterna", "Fujifilm Eterna", "富士 Eterna / 电影",
          ["Eterna", "Eterna Cinema", "Fuji Eterna"],
          "电影胶片模拟，低饱和、柔和高光与宽动态范围。",
          {"summary": "电影感、低饱和、柔和高光、宽动态",
           "traits": ["cinematic", "low_saturation", "soft_highlight_rolloff", "wide_dynamic"],
           "avoid": ["过度鲜艳", "硬切高光", "影调过平"]}, 9),
    _term("family", "fujifilm.acros", "Fujifilm Acros", "富士 Acros / 黑白",
          ["Acros", "Acros 100", "黑白"],
          "黑白胶片模拟，细腻层次与高反差。",
          {"summary": "黑白、细腻灰阶、较高反差",
           "traits": ["black_and_white", "fine_gradation", "high_contrast"],
           "avoid": ["残留彩色", "死黑死白"]}, 10),

    # ---------------- 索尼创意外观 ----------------
    _term("family", "sony.st", "Sony ST", "索尼 ST / 标准",
          ["ST", "Standard", "标准"], "索尼标准创意外观。",
          {"summary": "标准、自然、通用", "traits": ["standard", "natural_color"],
           "avoid": ["明显偏色"]}, 11),
    _term("family", "sony.pt", "Sony PT", "索尼 PT / 人像",
          ["PT", "Portrait", "人像"], "索尼人像创意外观。",
          {"summary": "柔和肤色、人像友好", "traits": ["portrait", "soft_skin"],
           "avoid": ["肤色偏绿偏灰"]}, 12),
    _term("family", "sony.nt", "Sony NT", "索尼 NT / 中性",
          ["NT", "Neutral", "中性"], "索尼中性创意外观。",
          {"summary": "中性低饱和、自然", "traits": ["neutral", "low_saturation"],
           "avoid": ["高饱和", "明显色偏"]}, 13),
    _term("family", "sony.fl", "Sony FL", "索尼 FL / 胶片",
          ["FL", "Film", "胶片"], "索尼胶片感创意外观。",
          {"summary": "胶片感、绿色偏青、红色偏橙", "traits": ["film_look", "green_cyan_shift"],
           "avoid": ["肤色失真", "暗部死黑"]}, 14),
    _term("family", "sony.fl2", "Sony FL2", "索尼 FL2", ["FL2"],
          "索尼 FL2 创意外观。", {"summary": "胶片感加强", "traits": ["film_look"]}, 15),
    _term("family", "sony.fl3", "Sony FL3", "索尼 FL3", ["FL3"],
          "索尼 FL3 创意外观。", {"summary": "胶片感加强", "traits": ["film_look"]}, 16),
    _term("family", "sony.in", "Sony IN", "索尼 IN", ["IN"],
          "索尼 IN 创意外观。", {"summary": "即时风格", "traits": ["instant_look"]}, 17),
    _term("family", "sony.sh", "Sony SH", "索尼 SH", ["SH"],
          "索尼 SH 创意外观。", {"summary": "柔和暖调", "traits": ["soft_warm"]}, 18),
    _term("family", "sony.vv", "Sony VV", "索尼 VV / 鲜艳", ["VV", "Vivid"],
          "索尼鲜艳创意外观。", {"summary": "高饱和高反差", "traits": ["high_saturation", "high_contrast"]}, 19),
    _term("family", "sony.vv2", "Sony VV2", "索尼 VV2", ["VV2"],
          "索尼 VV2 创意外观。", {"summary": "鲜艳加强", "traits": ["high_saturation"]}, 20),
    _term("family", "sony.se", "Sony SE", "索尼 SE", ["SE"],
          "索尼 SE 创意外观。", {"summary": "特别风格", "traits": ["special_look"]}, 21),
    _term("family", "sony.bw", "Sony BW", "索尼 BW / 黑白", ["BW", "Black White", "黑白"],
          "索尼黑白创意外观。", {"summary": "黑白", "traits": ["black_and_white"]}, 22),

    # ---------------- 哈苏 / 理光 ----------------
    _term("family", "hasselblad.hncs", "Hasselblad HNCS", "哈苏 HNCS",
          ["HNCS", "Hasselblad HNCS", "哈苏HNCS", "Natural Colour Solution",
           "HNCS Inspired", "Inspired"],
          "哈苏自然色彩方案（HNCS）：自然克制的色彩、柔和影调与真实肤色。",
          {"summary": "自然色彩、柔和影调、真实肤色、克制饱和",
           "traits": ["natural_color", "soft_rolloff", "faithful_skin", "restrained_saturation"],
           "avoid": ["过度风格化", "肤色偏橙偏灰", "高光硬切"]}, 23),
    _term("family", "ricoh.gr.positive", "Ricoh GR Positive", "理光 GR 正片",
          ["GR Positive", "GRPositive", "Positive Film", "正片"],
          "理光 GR 正片风格，浓郁色彩与胶片反差。",
          {"summary": "浓郁正片、胶片反差、蓝绿厚实",
           "traits": ["positive_film", "rich_color", "film_contrast"],
           "avoid": ["肤色过橙", "暗部死黑"]}, 24),
    _term("family", "ricoh.gr.negative", "Ricoh GR Negative", "理光 GR 负片",
          ["GR Negative", "GRNegative", "Negative Film", "负片"],
          "理光 GR 负片风格，低饱和柔和。",
          {"summary": "低饱和、柔和影调、复古负片",
           "traits": ["negative_film", "low_saturation", "soft_contrast"],
           "avoid": ["过度鲜艳", "死黑高光"]}, 25),
    _term("family", "ricoh.gr.bleach_bypass", "Ricoh GR Bleach Bypass", "理光 GR 漂白",
          ["GR Bleach Bypass", "Bleach Bypass", "漂白", "褪色"],
          "漂白风格，低饱和高反差。",
          {"summary": "漂白、低饱和、高反差、冷峻",
           "traits": ["bleach_bypass", "low_saturation", "high_contrast"],
           "avoid": ["色彩过艳", "影调过平"]}, 26),
    _term("family", "ricoh.gr.retro", "Ricoh GR Retro", "理光 GR 复古",
          ["GR Retro", "Retro", "复古"],
          "复古棕色影调。",
          {"summary": "复古暖调、柔和褪色",
           "traits": ["retro", "warm_tone", "soft_fade"],
           "avoid": ["色彩过冷", "高光溢出"]}, 27),
    _term("family", "ricoh.gr.hdr_tone", "Ricoh GR HDR Tone", "理光 GR HDR 色调",
          ["GR HDR Tone", "HDR Tone", "HDR"],
          "高动态色调风格。",
          {"summary": "高动态、细节保留、适中反差",
           "traits": ["hdr_tone", "detail_preserve"],
           "avoid": ["灰雾过重", "局部光晕"]}, 28),
    # ---------------- 胶片 stocks（Kodak / Fujifilm / Ilford） ----------------
    _term("family", "kodak.portra_400", "Kodak Portra 400", "柯达 Portra 400",
          ["Kodak Portra 400", "Portra 400"],
          "柯达 Portra 400 彩色负片：柔和肤色、温暖自然色调、宽容度高的经典人像胶卷。",
          {"summary": "柔和肤色、温暖自然、细腻层次、适度饱和",
           "traits": ["film_look", "faithful_skin", "warm_tone", "fine_gradation",
                      "moderate_saturation"],
           "avoid": ["肤色偏橙红", "高反差硬调", "明显偏色"]}, 29),
    _term("family", "kodak.portra_160", "Kodak Portra 160", "柯达 Portra 160",
          ["Kodak Portra 160", "Portra 160"],
          "柯达 Portra 160 彩色负片：低饱和、细腻柔和、干净肤色，反差低于 Portra 400。",
          {"summary": "低饱和、柔和反差、细腻肤色",
           "traits": ["film_look", "low_saturation", "soft_contrast", "faithful_skin",
                      "fine_gradation"],
           "avoid": ["肤色偏色", "过度鲜艳", "硬反差"]}, 30),
    _term("family", "kodak.portra_800", "Kodak Portra 800", "柯达 Portra 800",
          ["Kodak Portra 800", "Portra 800"],
          "柯达 Portra 800 彩色负片：温暖肤色、稍高反差与更明显颗粒感，适合低光人像。",
          {"summary": "暖调肤色、略高反差、明显胶片颗粒感",
           "traits": ["film_look", "warm_tone", "faithful_skin", "higher_contrast"],
           "avoid": ["肤色发灰", "冷调偏青", "过度平滑无胶片感"]}, 31),
    _term("family", "kodak.gold_200", "Kodak Gold 200", "柯达 Gold 200",
          ["Kodak Gold 200", "Gold 200"],
          "柯达 Gold 200 彩色负片：暖金色调、浓郁黄红、阳光日常感。",
          {"summary": "暖金色调、黄红浓郁、日常阳光感",
           "traits": ["film_look", "warm_golden_tone", "vivid_warm_color"],
           "avoid": ["冷调偏青", "肤色发灰", "低饱和寡淡"]}, 32),
    _term("family", "kodak.ektar_100", "Kodak Ektar 100", "柯达 Ektar 100",
          ["Kodak Ektar 100", "Ektar 100"],
          "柯达 Ektar 100 彩色负片：高饱和、高反差、鲜艳蓝红与极细颗粒。",
          {"summary": "高饱和、高反差、鲜艳蓝红",
           "traits": ["film_look", "high_saturation", "high_contrast", "vivid_blue_red"],
           "avoid": ["低饱和灰雾", "肤色过橙", "高光溢出"]}, 33),
    _term("family", "kodak.colorplus_200", "Kodak ColorPlus 200", "柯达 ColorPlus 200",
          ["Kodak ColorPlus 200", "ColorPlus 200"],
          "柯达 ColorPlus 200 彩色负片：暖调、略低反差、复古日常色彩。",
          {"summary": "暖调、略低反差、复古日常",
           "traits": ["film_look", "warm_tone", "vintage_color", "soft_contrast"],
           "avoid": ["冷硬高反差", "过度鲜艳"]}, 34),
    _term("family", "kodak.kodachrome_64", "Kodak Kodachrome 64", "柯达 Kodachrome 64",
          ["Kodak Kodachrome 64", "Kodachrome 64", "Kodachrome"],
          "柯达 Kodachrome 64 彩色反转片：浓郁红蓝、深沉饱和、强反差与复古质感。",
          {"summary": "浓郁红蓝、深沉饱和、强反差、复古",
           "traits": ["film_look", "high_saturation", "high_contrast", "vintage_color"],
           "avoid": ["色彩寡淡", "肤色偏青", "暗部死黑"]}, 35),
    _term("family", "kodak.ektachrome_100g", "Kodak Ektachrome 100G", "柯达 Ektachrome 100G",
          ["Kodak Ektachrome 100G", "Ektachrome 100G", "Ektachrome"],
          "柯达 Ektachrome 100G 彩色反转片：冷调通透、蓝天鲜艳、中性偏冷。",
          {"summary": "冷调通透、蓝天鲜艳、色彩干净",
           "traits": ["film_look", "cool_tone", "vivid_blue", "clean_transparency"],
           "avoid": ["暖黄偏色", "灰雾低饱和", "高光溢出"]}, 36),
    _term("family", "kodak.tri_x_400", "Kodak Tri-X 400", "柯达 Tri-X 400",
          ["Kodak Tri-X 400", "Tri-X 400", "Tri-X", "TriX"],
          "柯达 Tri-X 400 黑白负片：经典高反差黑白、明显颗粒、街头纪实感。",
          {"summary": "黑白、高反差、明显颗粒、纪实感",
           "traits": ["black_and_white", "high_contrast", "grainy_texture"],
           "avoid": ["残留彩色", "低反差灰平", "高光死白"]}, 37),
    _term("family", "kodak.t_max_3200", "Kodak T-Max 3200", "柯达 T-Max 3200",
          ["Kodak T-Max 3200", "T-Max 3200", "TMax 3200"],
          "柯达 T-Max 3200 黑白负片：高感粗颗粒、高反差黑白、暗部厚重。",
          {"summary": "黑白、高反差、粗颗粒、暗部厚重",
           "traits": ["black_and_white", "high_contrast", "heavy_grain"],
           "avoid": ["残留彩色", "画面灰平", "细节完全消失"]}, 38),
    _term("family", "fujifilm.pro_400h", "Fujifilm Pro 400H", "富士 Pro 400H",
          ["Fuji Pro 400H", "Pro 400H", "Pro400H"],
          "富士 Pro 400H 彩色负片：淡雅清新、冷调低饱和、柔和肤色与通透高光。",
          {"summary": "淡雅冷调、低饱和、柔和肤色、通透高光",
           "traits": ["film_look", "cool_tone", "low_saturation", "soft_contrast",
                      "gentle_skin"],
           "avoid": ["暖黄偏橙", "高饱和浓烈", "硬反差"]}, 39),
    _term("family", "fujifilm.superia_400", "Fujifilm Superia 400", "富士 Superia 400",
          ["Fuji Superia 400", "Superia 400", "Superia"],
          "富士 Superia 400 彩色负片：绿色偏青、鲜艳日常色彩、较强反差。",
          {"summary": "绿色偏青、色彩鲜艳、反差较强",
           "traits": ["film_look", "green_cyan_shift", "vivid_color", "moderate_contrast"],
           "avoid": ["暖红偏色", "灰色寡淡", "肤色过橙"]}, 40),
    _term("family", "fujifilm.velvia_50", "Fujifilm Velvia 50", "富士 Velvia 50",
          ["Fuji Velvia 50", "Velvia 50"],
          "富士 Velvia 50 彩色反转片：极高饱和与反差、深蓝绿与浓郁风光色彩。",
          {"summary": "高饱和、高反差、蓝绿浓郁、适合风光",
           "traits": ["film_look", "high_saturation", "high_contrast", "vivid_green_blue",
                      "deep_shadow"],
           "avoid": ["低饱和灰雾", "肤色过橙失真", "高光完全死白"]}, 41),
    _term("family", "fujifilm.provia_100f", "Fujifilm Provia 100F", "富士 Provia 100F",
          ["Fuji Provia 100F", "Provia 100F"],
          "富士 Provia 100F 彩色反转片：中性自然、色彩准确、反差适中的标准正片。",
          {"summary": "中性自然、色彩准确、反差适中",
           "traits": ["film_look", "neutral_color", "moderate_contrast", "accurate_color"],
           "avoid": ["明显偏色", "过度饱和", "灰雾"]}, 42),
    _term("family", "fujifilm.astia_100f", "Fujifilm Astia 100F", "富士 Astia 100F",
          ["Fuji Astia 100F", "Astia 100F"],
          "富士 Astia 100F 彩色反转片：柔和反差、自然肤色、适中饱和。",
          {"summary": "柔和反差、自然肤色、适中饱和",
           "traits": ["film_look", "soft_contrast", "gentle_skin", "moderate_saturation"],
           "avoid": ["过硬反差", "肤色偏红偏橙", "暗部死黑"]}, 43),
    _term("family", "fujifilm.neopan_acros_100", "Fujifilm Neopan Acros 100",
          "富士 Neopan Acros 100",
          ["Fuji Neopan Acros 100", "Neopan Acros 100", "Neopan Acros", "Neopan"],
          "富士 Neopan Acros 100 黑白负片：极细颗粒、平滑层次、细腻灰阶。",
          {"summary": "黑白、极细颗粒、平滑灰阶",
           "traits": ["black_and_white", "fine_gradation", "smooth_tonality"],
           "avoid": ["残留彩色", "粗糙噪点", "死黑死白"]}, 44),
    _term("family", "ilford.hp5_plus_400", "Ilford HP5 Plus 400", "依尔福 HP5 Plus 400",
          ["Ilford HP5 Plus 400", "HP5 Plus 400", "HP5 Plus", "HP5"],
          "依尔福 HP5 Plus 400 黑白负片：宽容、柔和反差、经典颗粒。",
          {"summary": "黑白、宽容柔和反差、经典颗粒",
           "traits": ["black_and_white", "moderate_contrast", "classic_grain"],
           "avoid": ["残留彩色", "高反差硬调", "高光死白"]}, 45),
    _term("family", "ilford.delta_100", "Ilford Delta 100", "依尔福 Delta 100",
          ["Ilford Delta 100", "Delta 100"],
          "依尔福 Delta 100 黑白负片：细腻颗粒、高锐度、平滑灰阶。",
          {"summary": "黑白、细颗粒、平滑灰阶、高锐度",
           "traits": ["black_and_white", "fine_grain", "smooth_tonality"],
           "avoid": ["残留彩色", "粗糙颗粒", "影调过平"]}, 46),
    _term("family", "ilford.delta_3200", "Ilford Delta 3200", "依尔福 Delta 3200",
          ["Ilford Delta 3200", "Delta 3200"],
          "依尔福 Delta 3200 黑白负片：高感粗颗粒、强反差黑白、暗部厚重。",
          {"summary": "黑白、粗颗粒、高感强反差",
           "traits": ["black_and_white", "high_iso_grain", "high_contrast"],
           "avoid": ["残留彩色", "画面灰平", "高光溢出"]}, 47),

    # ---------------- 徕卡官方 Look ----------------
    _term("family", "leica.pure", "Leica Pure", "徕卡 Pure", ["Leica Pure", "Pure"],
          "徕卡 Pure：纯净黑位、略低反差、自然克制的色彩。",
          {"summary": "纯净黑位、略低反差、克制自然",
           "traits": ["clean_black", "slightly_low_contrast", "restrained_color",
                      "natural_color"],
           "avoid": ["黑位发灰", "过度鲜艳", "明显偏色"]}, 48),
    _term("family", "leica.cine", "Leica Cine", "徕卡 Cine", ["Leica Cine", "Cine"],
          "徕卡 Cine 电影感：偏青绿、抬暗部、柔和高光与电影色调。",
          {"summary": "电影感、偏青绿、抬暗部、柔和高光",
           "traits": ["cinematic", "cyan_green_shift", "lifted_shadow", "soft_rolloff"],
           "avoid": ["暖黄偏色", "高反差硬切", "暗部死黑"]}, 49),
    _term("family", "leica.spectra", "Leica Spectra", "徕卡 Spectra",
          ["Leica Spectra", "Spectra"],
          "徕卡 Spectra：黑位明显抬起、暖调高光、复古褪色质感。",
          {"summary": "黑位抬起、暖调高光、复古褪色",
           "traits": ["lifted_black", "warm_highlight", "vintage_fade"],
           "avoid": ["黑位纯黑死沉", "冷调偏青", "过度鲜艳"]}, 50),
    _term("family", "leica.classic", "Leica Classic", "徕卡 Classic",
          ["Leica Classic", "Classic"],
          "徕卡 Classic：高饱和暖调、浓郁色彩与经典徕卡反差。",
          {"summary": "高饱和暖调、浓郁色彩、经典反差",
           "traits": ["high_saturation", "warm_tone", "classic_leica_contrast"],
           "avoid": ["低饱和寡淡", "冷调偏青", "肤色发灰"]}, 51),
    _term("family", "leica.natural", "Leica Natural", "徕卡 Natural",
          ["Leica Natural", "Natural"],
          "徕卡 Natural：中性自然、较高反差、干净色彩。",
          {"summary": "中性自然、较高反差、干净色彩",
           "traits": ["neutral_color", "higher_contrast", "natural_color"],
           "avoid": ["明显偏色", "灰雾低反差", "过度风格化"]}, 52),
    _term("family", "other.unclassified", "Unclassified", "未分类",
          ["unclassified", "unknown", "未分类"],
          "尚未归入已知品牌族的滤镜，需人工整理后再归类。",
          {"summary": "未知风格，仅按实际观感评价一致性",
           "traits": ["consistency", "naturalness"],
           "avoid": ["明显伪影", "严重偏色", "死黑死白"]}, 999),

    # ---------------- 特征 / 用途 ----------------
    _term("trait", "trait.high_contrast", "High Contrast", "高反差", ["高反差"]),
    _term("trait", "trait.soft_contrast", "Soft Contrast", "柔和反差", ["柔和反差", "低反差"]),
    _term("trait", "trait.green_cyan_shift", "Green-Cyan Shift", "绿色偏青", ["绿色偏青"]),
    _term("trait", "trait.orange_red_shift", "Orange-Red Shift", "红色偏橙", ["红色偏橙"]),
    _term("trait", "trait.cool_shadow", "Cool Shadow", "阴影偏冷", ["阴影偏冷"]),
    _term("trait", "trait.warm_highlight", "Warm Highlight", "高光偏暖", ["暖高光"]),
    _term("trait", "trait.low_saturation", "Low Saturation", "低饱和", ["低饱和"]),
    _term("trait", "trait.high_saturation", "High Saturation", "高饱和", ["高饱和"]),
    _term("trait", "trait.natural_color", "Natural Color", "自然色彩", ["自然色彩"]),
    _term("trait", "trait.faithful_skin", "Faithful Skin", "真实肤色", ["真实肤色"]),
    _term("trait", "trait.film_look", "Film Look", "胶片感", ["胶片感"]),
    _term("trait", "trait.black_and_white", "Black & White", "黑白", ["黑白"]),
    _term("use", "use.portrait", "Portrait", "人像", ["人像", "肤色"]),
    _term("use", "use.landscape", "Landscape", "风光", ["风光", "天空"]),
    _term("use", "use.street", "Street", "街拍", ["街拍", "纪实"]),
    _term("use", "use.lowlight", "Low Light", "低光", ["低光", "夜景"]),
    _term("use", "use.general", "General", "通用", ["通用"]),
    _term("look_type", "look_type.film_simulation", "Film Simulation", "胶片模拟", ["胶片模拟"]),
    _term("look_type", "look_type.camera_profile", "Camera Profile", "相机配置文件", ["DCP", "相机配置"]),
    _term("look_type", "look_type.lut", "LUT", "LUT 滤镜", ["cube", "LUT"]),
    _term("look_type", "look_type.sony_creative_look", "Sony Creative Look", "索尼创意外观",
          ["Creative Look", "创意外观"]),
]


def seed_terms() -> list[dict]:
    return [dict(t, aliases=list(t["aliases"]), traits=dict(t["traits"])) for t in _SEED_TERMS]


def norm_key(text) -> str:
    """归一化用于别名匹配：保留 ASCII 字母数字与 CJK，其余折叠为边界。"""
    raw = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    return "".join(ch for ch in raw if ch.isalnum())


def _slug(text: str, fallback: str = "unclassified") -> str:
    raw = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    raw = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-._")
    raw = re.sub(r"-{2,}", "-", raw)
    return raw or fallback


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def terms_with_seed(extra_terms: list[dict] | None = None) -> list[dict]:
    """把数据库额外词表与内置种子合并（数据库优先）。"""
    seen = {}
    for t in seed_terms():
        seen[(t["facet"], t["term"])] = t
    for t in extra_terms or []:
        item = {
            "facet": t.get("facet") or "tag",
            "term": t.get("term") or "",
            "label_en": t.get("label_en") or t.get("term") or "",
            "label_zh": t.get("label_zh") or t.get("label_en") or t.get("term") or "",
            "aliases": list(t.get("aliases") or []),
            "description": t.get("description") or "",
            "traits": dict(t.get("traits") or {}),
            "sort_order": int(t.get("sort_order") or 0),
        }
        if item["term"]:
            seen[(item["facet"], item["term"])] = item
    return list(seen.values())


def resolve_term(terms: list[dict], value, facet: str | None = None) -> dict | None:
    text = str(value or "").strip()
    if not text:
        return None
    pool = [t for t in terms if facet is None or t.get("facet") == facet]
    for t in pool:
        if t["term"] == text or t["term"].lower() == text.lower():
            return t
    n = norm_key(text)
    if not n:
        return None
    exact = []
    for t in pool:
        cands = [t["term"], t.get("label_en"), t.get("label_zh"),
                 *t.get("aliases", [])]
        cands += [p for p in t["term"].split(".") if p]
        if any(norm_key(c) == n for c in cands if c):
            exact.append(t)
    if exact:
        return exact[0]
    # 长别名子串匹配（仅对足够长的别名，避免 "nc"/"st" 误命中）
    best = None
    best_len = 0
    for t in pool:
        cands = [t["term"], t.get("label_en"), t.get("label_zh"),
                 *t.get("aliases", [])]
        for c in cands:
            cn = norm_key(c)
            if len(cn) >= 4 and cn in n and len(cn) > best_len:
                best, best_len = t, len(cn)
    return best


def _extract_text(meta: dict, entry: dict) -> str:
    parts = [
        meta.get("canonical_key"), meta.get("family"), meta.get("brand"),
        meta.get("look_id"), meta.get("look_name"), meta.get("display_name"),
        meta.get("description"), meta.get("tags"), meta.get("group"),
        (meta.get("source") or {}).get("filename"),
        (meta.get("look_source") or {}).get("filename"),
        (entry or {}).get("id"), (entry or {}).get("name"),
    ]
    parts += _as_list(meta.get("aliases"))
    return " | ".join(str(p) for p in parts if p)


def _infer_variant(text: str, family_term: str, meta_variant: str = "") -> str:
    if meta_variant:
        return _slug(meta_variant, "")
    n = norm_key(text)
    if family_term == "hasselblad.hncs":
        if "x2dii" in n or "x2d2" in n or "100cii" in n:
            return "x2d_ii"
        if "x2d100c" in n or ("x2d" in n and "100c" in n):
            return "x2d_100c"
        if "inspired" in n:
            return "inspired_snapseed"
    return ""


def _find_brand(terms: list[dict], text: str, explicit: str = "") -> dict | None:
    if explicit:
        hit = resolve_term(terms, explicit, "brand")
        if hit:
            return hit
    n = norm_key(text)
    best = None
    best_len = 0
    for t in terms:
        if t.get("facet") != "brand":
            continue
        cands = [t["term"], t.get("label_en"), t.get("label_zh"), *t.get("aliases", [])]
        for c in cands:
            cn = norm_key(c)
            if cn and (n.startswith(cn) or cn in n) and len(cn) > best_len:
                best, best_len = t, len(cn)
    return best or resolve_term(terms, "other", "brand")


def _find_family(terms: list[dict], text: str, explicit: str = "",
                 canonical_key: str = "", brand_term: str = "") -> tuple[dict | None, str]:
    """返回 (family term, 从 canonical_key 拆出的 variant)。"""
    pool = [t for t in terms if t.get("facet") == "family"]
    if canonical_key:
        key = _slug(canonical_key, "")
        # 最长前缀匹配 family term
        best = None
        for t in pool:
            if key == t["term"] or key.startswith(t["term"] + "."):
                if best is None or len(t["term"]) > len(best["term"]):
                    best = t
        if best is not None:
            rest = key[len(best["term"]):].lstrip(".")
            return best, rest
    if explicit:
        hit = resolve_term(terms, explicit, "family")
        if hit:
            return hit, ""
    n = norm_key(text)
    best = None
    best_len = 0
    for t in pool:
        if t["term"] == "other.unclassified":
            continue
        fam_brand = t["term"].split(".")[0]
        # 已知品牌上下文与家族品牌不一致时，禁止跨品牌别名误命中
        if (brand_term and brand_term not in ("other", fam_brand)
                and fam_brand != "other"):
            continue
        cands = [t["term"], t.get("label_en"), t.get("label_zh"), *t.get("aliases", [])]
        cands += [p for p in t["term"].split(".") if len(p) >= 4]
        for c in cands:
            cn = norm_key(c)
            if not cn:
                continue
            if len(cn) < 4:
                # 短型号/缩写仅在品牌已匹配且位于文本末尾时命中（如 zv1m2-st）
                if (brand_term and brand_term == fam_brand and len(cn) >= 2
                        and brand_term != "other" and n.endswith(cn)):
                    score = len(cn)
                    if score > best_len:
                        best, best_len = t, score
                continue
            if cn in n and len(cn) > best_len:
                best, best_len = t, len(cn)
    if best is not None:
        return best, ""
    return resolve_term(terms, "other.unclassified", "family"), ""


def _normalize_tags(terms: list[dict], raw_tags, auto_terms: list[str]) -> tuple[list[str], list[dict]]:
    """把标签别名归一为 term；未知标签生成待确认的 tag.xxx 词条。"""
    out: list[str] = []
    new_terms: list[dict] = []
    seen = set()

    def add(slug: str):
        if slug and slug not in seen:
            seen.add(slug)
            out.append(slug)

    for t in auto_terms:
        add(t)
    for raw in _as_list(raw_tags):
        if isinstance(raw, dict):
            raw = raw.get("term") or raw.get("tag") or raw.get("name") or ""
        text = str(raw or "").strip()
        if not text:
            continue
        hit = resolve_term(terms, text)
        if hit:
            add(hit["term"])
            continue
        slug = "tag." + _slug(text, "custom")
        if slug not in seen:
            seen.add(slug)
            out.append(slug)
            new_terms.append(_term("tag", slug, text, text, [text]))
    return out, new_terms


def normalize_record(meta: dict, entry: dict | None = None,
                     terms: list[dict] | None = None) -> dict:
    """把任意来源的元信息归一为规范键、标签与溯源记录。

    返回字段：
      canonical_key / brand / family / variant / tags / provenance / look_type /
      description / extra_terms（未知标签或未分类族需要写入词表的条目）。
    """
    meta = dict(meta or {})
    entry = dict(entry or {})
    pool = terms_with_seed(terms)
    text = _extract_text(meta, entry)

    canonical_raw = str(meta.get("canonical_key") or "").strip().lower()
    brand = _find_brand(pool, canonical_raw or text, str(meta.get("brand") or ""))
    family, key_variant = _find_family(
        pool, text, str(meta.get("family") or ""), canonical_raw,
        brand["term"] if brand else "")
    if family is None:
        family = resolve_term(pool, "other.unclassified", "family")
    if (brand is None or brand["term"] == "other") and family and family["term"] != "other.unclassified":
        fb = resolve_term(pool, family["term"].split(".")[0], "brand")
        if fb:
            brand = fb
    variant = _infer_variant(text, family["term"],
                             str(meta.get("variant") or key_variant or ""))
    extra_terms: list[dict] = []
    if family["term"] == "other.unclassified" and canonical_raw:
        # 显式给出的规范键未知时，保留用户规范键下的族，生成待整理词条
        candidate = canonical_raw
        parts = candidate.split(".")
        if len(parts) >= 2:
            fam_term = ".".join(parts[:2])
            if not resolve_term(pool, fam_term, "family"):
                fam = _term("family", fam_term, fam_term, fam_term, [fam_term],
                            "由导入数据自动登记，待人工补充标签与特征卡。", {}, 500)
                extra_terms.append(fam)
                family = fam
                if len(parts) > 2:
                    variant = variant or _slug(".".join(parts[2:]), "")
                hit_brand = resolve_term(pool, parts[0], "brand")
                if hit_brand:
                    brand = hit_brand
                    extra_terms.append(hit_brand)

    if canonical_raw and family is not None:
        if canonical_raw == family["term"] or canonical_raw.startswith(family["term"] + "."):
            canonical_key = canonical_raw
            rest = canonical_raw[len(family["term"]):].lstrip(".")
            if rest:
                variant = rest
        else:
            canonical_key = family["term"] + (f".{variant}" if variant else "")
    else:
        canonical_key = family["term"] + (f".{variant}" if variant else "")
    if variant and canonical_key == family["term"]:
        canonical_key = canonical_key + "." + variant
    canonical_key = _slug(canonical_key, "other.unclassified")

    look_type = str(meta.get("look_type") or "").strip()
    if not look_type:
        sf = str(meta.get("source_form") or "").lower()
        src = meta.get("source") if isinstance(meta.get("source"), dict) else {}
        fmt = str(src.get("format") or "").lower()
        if fmt in ("cube", "dcp"):
            look_type = "look_type.lut" if fmt == "cube" else "look_type.camera_profile"
        elif "dcp" in text.lower():
            look_type = "look_type.camera_profile"
        elif family["term"].startswith("sony."):
            look_type = "look_type.sony_creative_look"
        elif family["term"].startswith("fujifilm."):
            look_type = "look_type.film_simulation"
        elif sf in ("cube",):
            look_type = "look_type.lut"
    if look_type:
        hit = resolve_term(pool, look_type, "look_type")
        look_type = hit["term"] if hit else look_type

    auto_terms = [brand["term"], family["term"]]
    if look_type:
        auto_terms.append(look_type)
    tags, new_tag_terms = _normalize_tags(pool, meta.get("tags"), auto_terms)
    extra_terms.extend(new_tag_terms)

    src = meta.get("source") if isinstance(meta.get("source"), dict) else {}
    look_source = meta.get("look_source") if isinstance(meta.get("look_source"), dict) else {}
    fit = meta.get("fit_summary") if isinstance(meta.get("fit_summary"), dict) else {}
    chain = meta.get("input_chain") if isinstance(meta.get("input_chain"), dict) else {}
    if not chain and isinstance(fit.get("chain"), dict):
        chain = fit["chain"]
    pipeline = meta.get("pipeline") if isinstance(meta.get("pipeline"), dict) else {}
    if not pipeline and fit:
        pipeline = {
            k: fit.get(k) for k in ("tool", "mode", "kind", "style", "scale",
                                    "target_sat", "exposure_ev", "source")
            if fit.get(k) is not None
        }
    source_form = str(meta.get("source_form") or "").strip().lower()
    if not source_form:
        fmt = str(src.get("format") or look_source.get("format") or "").strip().lower()
        if fmt in ("cube", "dcp"):
            source_form = fmt
        elif meta.get("mode") == "tune" or fmt == "look":
            source_form = "look_tune"
        elif fit:
            source_form = "bin_fit"
        elif meta.get("kind") in ("cube", "dcp"):
            source_form = meta.get("kind")
        else:
            source_form = "bin"
    if source_form == "fit":
        source_form = "bin_fit"

    description = str(meta.get("description") or family.get("description") or "").strip()
    provenance = {
        "canonical_key": canonical_key,
        "brand": brand["term"] if brand else "",
        "family": family["term"] if family else "",
        "variant": variant,
        "source_form": source_form,
        "source_vendor": str(meta.get("source_vendor")
                             or (brand.get("label_en") if brand else "") or ""),
        "source_author": str(meta.get("source_author") or ""),
        "source_url": str(meta.get("source_url") or ""),
        "license": str(meta.get("license") or ""),
        "source_filename": str(meta.get("source_filename")
                               or src.get("filename") or look_source.get("filename") or ""),
        "source_sha256": str(meta.get("source_sha256")
                             or src.get("sha256") or look_source.get("sha256") or ""),
        "input_chain": chain or None,
        "pipeline": pipeline or None,
        "fit_summary": fit or None,
        "description": description,
    }
    return {
        "canonical_key": canonical_key,
        "brand": brand["term"] if brand else "other",
        "family": family["term"] if family else "other.unclassified",
        "variant": variant,
        "tags": tags,
        "look_type": look_type,
        "description": description,
        "provenance": provenance,
        "extra_terms": extra_terms,
        "family_traits": family.get("traits") or {} if family else {},
    }


def subject_sha256(recipe: dict) -> str:
    """评价主体哈希：与 recipe 内容绑定（忽略 payload_sha256）。"""
    import hashlib
    import json
    clean = {k: v for k, v in dict(recipe or {}).items() if k != "payload_sha256"}
    raw = json.dumps(clean, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def eval_rubric_for_family(family_term: str, terms: list[dict] | None = None) -> dict:
    pool = terms_with_seed(terms)
    hit = resolve_term(pool, family_term, "family")
    if not hit:
        hit = resolve_term(pool, "other.unclassified", "family")
    return {
        "family": hit["term"],
        "label_en": hit.get("label_en") or hit["term"],
        "label_zh": hit.get("label_zh") or hit["term"],
        "description": hit.get("description") or "",
        "traits": hit.get("traits") or {},
    }
