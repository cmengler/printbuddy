/** Material names a preset title can be split on. Longer names are not required:
 *  the scan uses a word boundary, so "PLA" does not match inside "PLASTIC". */
export const MATERIAL_TYPES = ['PLA', 'PETG', 'PCTG', 'ABS', 'ASA', 'TPU', 'PC', 'PA', 'NYLON', 'PVA', 'HIPS', 'PP', 'PET'];

/** Split a slicer preset title into brand, material, and the words after the material. */
export function parsePresetName(name: string): { material: string; brand: string; variant: string } {
  const withoutSuffix = name.replace(/@.+$/, '').trim();
  const upperName = withoutSuffix.toUpperCase();

  // "X Support for Y": the filament type is Y, not X.
  // "PLA Support for PETG PETG Basic" → material is PETG.
  const supportMatch = upperName.match(/\bSUPPORT\s+FOR\s+/);
  if (supportMatch && supportMatch.index !== undefined) {
    const afterSupport = upperName.slice(supportMatch.index + supportMatch[0].length);
    for (const mat of MATERIAL_TYPES) {
      const regex = new RegExp(`\\b${mat}\\b`);
      if (regex.test(afterSupport)) {
        const brand = withoutSuffix.slice(0, supportMatch.index).trim();
        return { material: mat, brand, variant: 'Support' };
      }
    }
  }

  for (const mat of MATERIAL_TYPES) {
    const regex = new RegExp(`\\b${mat}\\b`, 'i');
    if (regex.test(upperName)) {
      const parts = withoutSuffix.split(regex);
      const brand = parts[0]?.trim() || '';
      const variant = parts[1]?.trim() || '';
      return { material: mat, brand, variant };
    }
  }

  const parts = withoutSuffix.split(/\s+/);
  if (parts.length >= 2) {
    return { material: parts[1], brand: parts[0], variant: parts.slice(2).join(' ') };
  }

  return { material: withoutSuffix, brand: '', variant: '' };
}
