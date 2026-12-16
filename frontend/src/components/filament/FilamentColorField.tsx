import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { getSwatchStyle } from '../../utils/colors';

const COLOR_NAME_MAP: Record<string, string> = {
  white: 'FFFFFF',
  black: '000000',
  red: 'FF0000',
  green: '00FF00',
  blue: '0000FF',
  yellow: 'FFFF00',
  cyan: '00FFFF',
  magenta: 'FF00FF',
  orange: 'FFA500',
  purple: '800080',
  pink: 'FFC0CB',
  brown: '8B4513',
  gray: '808080',
  grey: '808080',
  'jade white': 'FFFEF2',
  ivory: 'FFFFF0',
  beige: 'F5F5DC',
  cream: 'FFFDD0',
  silver: 'C0C0C0',
  gold: 'FFD700',
  bronze: 'CD7F32',
  copper: 'B87333',
  navy: '000080',
  teal: '008080',
  olive: '808000',
  maroon: '800000',
  coral: 'FF7F50',
  salmon: 'FA8072',
  lime: '32CD32',
  mint: '98FF98',
  'forest green': '228B22',
  'sky blue': '87CEEB',
  'royal blue': '4169E1',
  turquoise: '40E0D0',
  lavender: 'E6E6FA',
  violet: 'EE82EE',
  plum: 'DDA0DD',
  tan: 'D2B48C',
  chocolate: 'D2691E',
  charcoal: '36454F',
  slate: '708090',
  transparent: '000000',
  natural: 'F5F5DC',
  wood: 'DEB887',
};

const QUICK_COLORS_BASIC = [
  { name: 'White', hex: 'FFFFFF' },
  { name: 'Black', hex: '000000' },
  { name: 'Red', hex: 'FF0000' },
  { name: 'Blue', hex: '0000FF' },
  { name: 'Green', hex: '00AA00' },
  { name: 'Yellow', hex: 'FFFF00' },
  { name: 'Orange', hex: 'FFA500' },
  { name: 'Gray', hex: '808080' },
];

const QUICK_COLORS_EXTENDED = [
  { name: 'Cyan', hex: '00FFFF' },
  { name: 'Magenta', hex: 'FF00FF' },
  { name: 'Purple', hex: '800080' },
  { name: 'Pink', hex: 'FFC0CB' },
  { name: 'Brown', hex: '8B4513' },
  { name: 'Beige', hex: 'F5F5DC' },
  { name: 'Navy', hex: '000080' },
  { name: 'Teal', hex: '008080' },
  { name: 'Lime', hex: '32CD32' },
  { name: 'Gold', hex: 'FFD700' },
  { name: 'Silver', hex: 'C0C0C0' },
  { name: 'Maroon', hex: '800000' },
  { name: 'Olive', hex: '808000' },
  { name: 'Coral', hex: 'FF7F50' },
  { name: 'Salmon', hex: 'FA8072' },
  { name: 'Turquoise', hex: '40E0D0' },
  { name: 'Violet', hex: 'EE82EE' },
  { name: 'Indigo', hex: '4B0082' },
  { name: 'Chocolate', hex: 'D2691E' },
  { name: 'Tan', hex: 'D2B48C' },
  { name: 'Slate', hex: '708090' },
  { name: 'Charcoal', hex: '36454F' },
  { name: 'Ivory', hex: 'FFFFF0' },
  { name: 'Cream', hex: 'FFFDD0' },
];

function colorNameToHex(name: string): string | null {
  return COLOR_NAME_MAP[name.toLowerCase().trim()] || null;
}

/** Quick swatches plus a name-or-hex field. Used by both slot dialogs. */
export function FilamentColorField({
  colorHex,
  colorInput,
  displayColor,
  onHex,
  onInput,
}: {
  colorHex: string;
  colorInput: string;
  displayColor: string;
  onHex: (hex: string) => void;
  onInput: (input: string) => void;
}) {
  const { t } = useTranslation();
  const [showExtended, setShowExtended] = useState(false);

  return (
    <>
      <div className="flex flex-wrap gap-1.5 mb-2">
        {QUICK_COLORS_BASIC.map((color) => (
          <button
            key={color.hex}
            type="button"
            onClick={() => {
              onHex(color.hex);
              onInput(color.name);
            }}
            className={`w-7 h-7 rounded-md border-2 transition-all ${
              colorHex === color.hex ? 'border-bambu-green scale-110' : 'border-white/20 hover:border-white/40'
            }`}
            style={{ backgroundColor: `#${color.hex}` }}
            title={color.name}
          />
        ))}
        <button
          type="button"
          onClick={() => setShowExtended((open) => !open)}
          className="w-7 h-7 rounded-md border-2 border-white/20 hover:border-white/40 flex items-center justify-center text-white/60 hover:text-white/80 transition-all text-xs"
          title={showExtended ? t('configureAmsSlot.showLessColors') : t('configureAmsSlot.showMoreColors')}
        >
          {showExtended ? '−' : '+'}
        </button>
      </div>
      {showExtended && (
        <div className="flex flex-wrap gap-1.5 mb-2">
          {QUICK_COLORS_EXTENDED.map((color) => (
            <button
              key={color.hex}
              type="button"
              onClick={() => {
                onHex(color.hex);
                onInput(color.name);
              }}
              className={`w-7 h-7 rounded-md border-2 transition-all ${
                colorHex === color.hex ? 'border-bambu-green scale-110' : 'border-white/20 hover:border-white/40'
              }`}
              style={{ backgroundColor: `#${color.hex}` }}
              title={color.name}
            />
          ))}
        </div>
      )}
      <div className="flex gap-2 items-center">
        <div
          className="w-10 h-10 rounded-lg border-2 border-white/20 flex-shrink-0"
          style={getSwatchStyle(displayColor)}
        />
        <input
          type="text"
          placeholder={t('configureAmsSlot.colorPlaceholder')}
          value={colorInput}
          onChange={(e) => {
            const input = e.target.value;
            onInput(input);
            const nameHex = colorNameToHex(input);
            if (nameHex) {
              onHex(nameHex);
              return;
            }
            const cleaned = input.replace(/[^0-9A-Fa-f]/g, '').toUpperCase();
            if (cleaned.length === 6) {
              onHex(cleaned);
            } else if (cleaned.length === 3) {
              onHex(cleaned.split('').map((c) => c + c).join(''));
            }
          }}
          className="flex-1 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder:text-bambu-gray focus:border-bambu-green focus:outline-none text-sm"
        />
        {colorHex && (
          <button
            type="button"
            onClick={() => {
              onHex('');
              onInput('');
            }}
            className="px-2 py-1 text-xs text-bambu-gray hover:text-white bg-bambu-dark-tertiary rounded"
            title={t('configureAmsSlot.clearCustomColor')}
          >
            {t('configureAmsSlot.clear')}
          </button>
        )}
      </div>
      {colorHex && (
        <p className="text-xs text-bambu-gray mt-1.5">{t('configureAmsSlot.hexLabel', { hex: colorHex })}</p>
      )}
    </>
  );
}
