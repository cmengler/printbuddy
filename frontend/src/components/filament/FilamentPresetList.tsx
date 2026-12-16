import { useTranslation } from 'react-i18next';

export interface FilamentPresetChoice {
  id: string;
  name: string;
  source: 'local' | 'orca_cloud' | 'cloud' | 'builtin';
}

/** The preset rows shared by Configure AMS Slot and Configure Toolhead. */
export function FilamentPresetList({
  presets,
  selectedId,
  onSelect,
  emptyLabel,
}: {
  presets: FilamentPresetChoice[];
  selectedId: string;
  onSelect: (id: string) => void;
  emptyLabel: string;
}) {
  const { t } = useTranslation();

  if (presets.length === 0) {
    return <p className="text-center py-4 text-bambu-gray">{emptyLabel}</p>;
  }

  return (
    <>
      {presets.map((preset) => (
        <button
          key={preset.id}
          type="button"
          data-preset-id={preset.id}
          onClick={() => onSelect(preset.id)}
          className={`group w-full p-2 rounded-lg border text-left transition-colors ${
            selectedId === preset.id
              ? 'bg-bambu-green/20 border-bambu-green'
              : 'bg-bambu-dark border-bambu-dark-tertiary hover:border-bambu-gray'
          }`}
        >
          <div className="flex items-center justify-between">
            <span className="text-white text-sm truncate group-hover:whitespace-normal group-hover:break-all" title={preset.name}>
              {preset.name}
            </span>
            <div className="flex items-center gap-1 flex-shrink-0">
              {preset.source === 'local' && (
                <span className="text-xs px-1.5 py-0.5 rounded bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-400">
                  {t('profiles.localProfiles.badge')}
                </span>
              )}
              {preset.source === 'orca_cloud' && (
                <span className="text-xs px-1.5 py-0.5 rounded bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-400">
                  {t('configureAmsSlot.orcaCloud')}
                </span>
              )}
              {preset.source === 'cloud' && (
                <span className="text-xs px-1.5 py-0.5 rounded bg-bambu-blue/20 text-bambu-blue">
                  {t('configureAmsSlot.bambuCloud')}
                </span>
              )}
              {preset.source === 'builtin' && (
                <span className="text-xs px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400">
                  {t('configureAmsSlot.builtin')}
                </span>
              )}
            </div>
          </div>
        </button>
      ))}
    </>
  );
}
