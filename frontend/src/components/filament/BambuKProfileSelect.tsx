import { useCallback, useEffect, useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ChevronDown, Loader2 } from 'lucide-react';
import { api } from '../../api/client';
import type { KProfile } from '../../api/client';
import { toFilamentId } from '../spool-form/utils';
import { flowApplies, flowLabel, normaliseFlow } from '../../utils/nozzleFlow';

export interface KProfilePresetMatch {
  fullName: string;
  material: string;
  brand: string;
  filamentId: string;
}

export interface KProfileSelectProps {
  printerId: number;
  nozzleDiameter: string;
  isOpen: boolean;
  extruderId?: number;
  caliIdx?: number | null;
  trayInfoIdx?: string;
  selectedPresetId: string;
  openedPresetId: string;
  selectedPresetInfo: KProfilePresetMatch | null;
  configuredCaliIdx?: number | null;
  configuredExtruder?: number | null;
  value: KProfile | null;
  onChange: (profile: KProfile | null) => void;
}

// Identity of a K-profile inside the picker. Both profile lists are
// deduplicated on name+k_value, so this is unique across the whole option set
// — unlike the bare name, which two profiles can share (#2710).
// Option identity. The extruder has to be in here: the printer's calibration
// table is numbered per nozzle, so one filament calibrated on both hotends gives
// two profiles with the same name — and on a Filament Track Switch machine they
// are both offered, because such a slot can reach either nozzle. Keying on
// name+K alone made the two indistinguishable and, when their K happened to
// match, silently collapsed them into whichever came first.
function kProfileOptionValue(profile: KProfile): string {
  return `${profile.extruder_id ?? 0}|${profile.name}|${profile.k_value}`;
}

// "[HF] " / "[S] " for a profile measured on a high-flow or standard nozzle;
// nothing where the printer declares no flow (an X1C declares none).
function kProfileFlowPrefix(profile: KProfile): string {
  const label = flowLabel(normaliseFlow(profile.nozzle_id));
  return label ? `[${label}] ` : '';
}

/**
 * Does the printer file its calibration table per hotend?
 *
 * It is not a property of the machine but of the table it sent. When the
 * slot's own hotend appears in it, an index means "entry N of *that* hotend's
 * table" and the tagging is load-bearing. When the hotend appears nowhere, the
 * tagging says nothing about this slot and scoping by it only hides profiles
 * the slot really does use.
 */
function tableNamesThisHotend(profiles: KProfile[], extruderId: number | undefined): boolean {
  if (extruderId === undefined) return false;
  return profiles.some(p => (p.extruder_id ?? 0) === extruderId);
}

/**
 * The profile a slot's `cali_idx` points at.
 *
 * Scoped to the slot's own hotend where the table names it: on the
 * maintainer's H2C, index 16 is the left hotend's black PLA at K=0.018 and
 * index 15 is the right's at K=0.020, so a right-hand slot bound to 16 must
 * come up empty rather than follow the index into the left's table.
 *
 * Where the table does not name the hotend, the printer is filing one profile
 * per filament instead — an X2D's second AMS points at the same entries as its
 * first — and demanding a match found nothing at all, leaving every slot on
 * that AMS unconfigured with no error (#3044). There the index stands alone.
 */
function findProfileByCaliIdx(
  profiles: KProfile[],
  caliIdx: number,
  extruderId: number | undefined
): KProfile | undefined {
  if (tableNamesThisHotend(profiles, extruderId)) {
    return profiles.find(p => p.slot_id === caliIdx && (p.extruder_id ?? 0) === extruderId);
  }
  return profiles.find(p => p.slot_id === caliIdx);
}

// Suffix naming the hotend a profile was calibrated on, for printers that have
// more than one. Empty on single-nozzle machines, where it would be noise.
function kProfileNozzleSuffix(profile: KProfile, isDualNozzle: boolean, t: (k: string) => string): string {
  if (!isDualNozzle) return '';
  return ` \u00b7 ${profile.extruder_id === 1 ? t('common.left') : t('common.right')}`;
}

export function BambuKProfileSelect({
  printerId,
  nozzleDiameter,
  isOpen,
  extruderId,
  caliIdx,
  trayInfoIdx,
  selectedPresetId,
  openedPresetId,
  selectedPresetInfo,
  configuredCaliIdx,
  configuredExtruder,
  value,
  onChange,
}: KProfileSelectProps) {
  const { t } = useTranslation();

  // A printer that doesn't answer is an error (#3404), after the backend has
  // already asked it three times: asking again only keeps the dialog loading.
  const { data: kprofilesData, isLoading: kprofilesLoading, isError: kprofilesUnread } = useQuery({
    queryKey: ['kprofiles', printerId, nozzleDiameter],
    queryFn: () => api.getKProfiles(printerId, nozzleDiameter),
    enabled: isOpen && !!printerId,
    retry: false,
  });

  // The flow of the nozzle on the slot's hotend, from the printer status the
  // printer card already keeps (H2-series report HH01 / HS01; others nothing).
  const { data: printerStatus } = useQuery({
    queryKey: ['printerStatus', printerId],
    queryFn: () => api.getPrinterStatus(printerId),
    enabled: isOpen,
  });
  const fittedFlow = useMemo(() => {
    const nozzles = printerStatus?.nozzles ?? [];
    const extruder = extruderId ?? 0;
    return normaliseFlow(nozzles[extruder]?.nozzle_type) ?? normaliseFlow(nozzles[0]?.nozzle_type);
  }, [printerStatus?.nozzles, extruderId]);

  // Dual-nozzle if the printer reported calibration profiles for more than one
  // extruder. Self-contained, and exactly the condition under which naming the
  // hotend on each option is worth the space.
  const isDualNozzleProfiles = useMemo(
    () => new Set((kprofilesData?.profiles ?? []).map(p => p.extruder_id ?? 0)).size > 1,
    [kprofilesData?.profiles]
  );

  const matchingKProfiles = useMemo(() => {
    if (!kprofilesData?.profiles) return [];
    if (!selectedPresetInfo) {
      // Assigned-but-unconfigured slot (filament loaded but the printer hasn't
      // bound a preset yet: tray_type=""/tray_info_idx=""/no slot_preset_mappings
      // row). The cali_idx safety net further down lives past the main name+id
      // matcher and never runs from here, so surface the slot's currently-active
      // K-profile directly so Configure Slot keeps showing it across reopen
      // instead of dropping to default 0.020 (#1689 follow-up).
      const activeIdx = caliIdx;
      if (activeIdx != null && activeIdx > 0) {
        const active = findProfileByCaliIdx(kprofilesData.profiles, activeIdx, extruderId);
        if (active) return [active];
      }
      return [];
    }

    const { fullName, material, brand, filamentId } = selectedPresetInfo;
    const upperFullName = fullName.toUpperCase();
    const upperMaterial = material.toUpperCase();
    // "Generic" leads every built-in Bambu preset name ("Generic PLA",
    // "Generic PETG") but is not a manufacturer (#2710). Treating it as one
    // put the filter into brand-gated mode and demanded "GENERIC" in the
    // K-profile name, which no real profile has — so selecting a built-in
    // generic preset matched nothing at all.
    const upperBrand = brand.toUpperCase() === 'GENERIC' ? '' : brand.toUpperCase();
    const presetFid = filamentId;

    if (!upperMaterial || upperMaterial.length < 2) return [];

    const filtered = kprofilesData.profiles.filter(p => {
      // Preferred: exact filament_id match (#1688). A user's custom K-profile
      // whose name doesn't agree with the slicer preset still surfaces when
      // both sides agree on filament_id.
      //
      // Generic GFx99 ids count here too (#2710). The equality test already
      // means both sides carry the *same* id, so the old "generic ids
      // over-match" exclusion could only ever fire when the selected preset
      // was itself the generic one — precisely the case where the match is
      // right. The printer keeps one calibration table per filament_id, so a
      // slot on "Generic PLA" should offer every profile calibrated under
      // Generic PLA, whatever the user named them.
      if (presetFid) {
        const calFid = toFilamentId(p.filament_id);
        if (calFid && calFid === presetFid) {
          return true;
        }
      }

      const profileName = p.name.toUpperCase();

      if (upperBrand) {
        if (!profileName.includes(upperBrand)) {
          return false;
        }
        if (!profileName.includes(upperMaterial)) {
          return false;
        }
        return true;
      }

      if (profileName.includes(upperFullName)) {
        return true;
      }

      if (profileName.includes(upperMaterial)) {
        return true;
      }

      const aliases: Record<string, string[]> = {
        'NYLON': ['PA', 'PA-CF', 'PA6'],
        'PA': ['NYLON'],
      };

      const materialAliases = aliases[upperMaterial] || [];
      for (const alias of materialAliases) {
        if (profileName.includes(alias)) {
          return true;
        }
      }

      return false;
    });

    // Scope to the slot's own nozzle where the table names it: a K-profile
    // calibrated on the other hotend is not a match for this slot, and offering
    // it as one is how the wrong K got bound. Those profiles are still
    // reachable below under "Other", where the option label names the hotend.
    //
    // Where the table names no profile on this hotend at all, scoping emptied
    // the list instead — the X2D case in #3044, where the second AMS's slots
    // point at the first's entries — so the tagging is ignored rather than
    // enforced.
    const onThisHotend = tableNamesThisHotend(kprofilesData.profiles, extruderId)
      ? filtered.filter(p => (p.extruder_id ?? 0) === extruderId)
      : filtered;
    // And to the flow of the nozzle fitted there: a K measured on a high-flow
    // nozzle is not a fact about a standard one, and the backend does not apply
    // it at assign time. Unknown flow on either side matches (an X1C reports
    // none). The others stay reachable under "Other", labelled [HF] / [S].
    const onThisNozzle = onThisHotend.filter(p => flowApplies(p.nozzle_id, fittedFlow));

    const seen = new Map<string, KProfile>();
    for (const profile of onThisNozzle) {
      const key = kProfileOptionValue(profile);
      if (!seen.has(key)) seen.set(key, profile);
    }

    const result = Array.from(seen.values());

    // Always include the slot's currently-active K-profile (by cali_idx / slot_id),
    // even if its name and filament_id didn't match the selected preset (#1689).
    // A spool assigned under "Generic PLA" can have a K-profile actively bound on
    // the printer whose filament_id differs from "Generic PLA"; without this
    // safety net the modal shows "not assigned, default 0.020" while the printer
    // card's hover-card correctly shows the active profile.
    //
    // Only while the selected preset is still the slot's own, though: the
    // active profile belongs to whatever filament the slot is on now. Offered
    // for a different filament, the auto-select below picked it, and the
    // backend then realigned the slot to that profile's filament -- so
    // configuring Azurefilm on a slot that held Devil Design re-sent Devil
    // Design (#3216).
    const activeIdx = caliIdx;
    const onSlotsOwnPreset = (!!openedPresetId && selectedPresetId === openedPresetId)
      || (!!presetFid && presetFid === toFilamentId(trayInfoIdx));
    if (onSlotsOwnPreset && activeIdx != null && activeIdx > 0 && !result.some(p => p.slot_id === activeIdx)) {
      const active = findProfileByCaliIdx(kprofilesData.profiles, activeIdx, extruderId);
      if (active) result.unshift(active);
    }

    return result;
  }, [kprofilesData?.profiles, selectedPresetInfo, extruderId, caliIdx, trayInfoIdx, selectedPresetId, openedPresetId, fittedFlow]);

  const otherKProfiles = useMemo(() => {
    if (!kprofilesData?.profiles) return [];
    const matched = new Set(matchingKProfiles.map(p => kProfileOptionValue(p)));
    const seen = new Map<string, KProfile>();
    for (const profile of kprofilesData.profiles) {
      const key = kProfileOptionValue(profile);
      if (matched.has(key)) continue;
      if (!seen.has(key)) seen.set(key, profile);
    }
    return Array.from(seen.values()).sort((a, b) => a.name.localeCompare(b.name));
  }, [kprofilesData?.profiles, matchingKProfiles]);

  const hasAnyKProfile = matchingKProfiles.length > 0 || otherKProfiles.length > 0;
  const selectedMaterial = selectedPresetInfo?.fullName || '';

  const selectKProfileByValue = useCallback((next: string) => {
    if (!next) {
      onChange(null);
      return;
    }
    const profile = matchingKProfiles.find(p => kProfileOptionValue(p) === next)
      || otherKProfiles.find(p => kProfileOptionValue(p) === next)
      || null;
    onChange(profile);
  }, [matchingKProfiles, otherKProfiles, onChange]);

  // Auto-select the best matching K profile when the preset changes. The shell
  // keeps that selection in a ref written during render, so the save reads the
  // profile the picker is showing.
  useEffect(() => {
    if (matchingKProfiles.length > 0) {
      if (configuredCaliIdx != null) {
        const configured = findProfileByCaliIdx(
          matchingKProfiles,
          configuredCaliIdx,
          configuredExtruder ?? extruderId,
        );
        if (configured) {
          onChange(configured);
          return;
        }
      }
      if (caliIdx != null && caliIdx > 0) {
        const active = findProfileByCaliIdx(matchingKProfiles, caliIdx, extruderId);
        if (active) {
          onChange(active);
          return;
        }
      }
      onChange(matchingKProfiles[0]);
    } else {
      onChange(null);
    }
  }, [
    selectedPresetId,
    matchingKProfiles,
    configuredCaliIdx,
    configuredExtruder,
    caliIdx,
    extruderId,
    onChange,
  ]);

  return (
    <div>
      <label className="block text-sm text-bambu-gray mb-2">
        {t('configureAmsSlot.kProfileLabel')}
        {selectedMaterial && (
          <span className="ml-2 text-xs text-bambu-blue">
            {t('configureAmsSlot.filteringFor', { material: selectedMaterial })}
          </span>
        )}
      </label>
      {kprofilesLoading ? (
        <Loader2 className="w-4 h-4 text-bambu-green animate-spin" />
      ) : hasAnyKProfile ? (
        <div className="relative">
          <select
            value={value ? kProfileOptionValue(value) : ''}
            onChange={(e) => selectKProfileByValue(e.target.value)}
            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none appearance-none pr-10"
          >
            <option value="">{t('configureAmsSlot.noKProfile')}</option>
            {matchingKProfiles.map((profile) => (
              <option key={kProfileOptionValue(profile)} value={kProfileOptionValue(profile)}>
                {kProfileFlowPrefix(profile)}{profile.name} (K={profile.k_value}){kProfileNozzleSuffix(profile, isDualNozzleProfiles, t)}
              </option>
            ))}
            {otherKProfiles.length > 0 && (
              <optgroup label={t('configureAmsSlot.otherKProfiles')}>
                {otherKProfiles.map((profile) => (
                  <option key={kProfileOptionValue(profile)} value={kProfileOptionValue(profile)}>
                    {kProfileFlowPrefix(profile)}{profile.name} (K={profile.k_value}){kProfileNozzleSuffix(profile, isDualNozzleProfiles, t)}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
          <ChevronDown className="absolute right-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray pointer-events-none" />
        </div>
      ) : kprofilesUnread ? (
        <p className="text-sm text-amber-700 dark:text-amber-400 py-2">
          {t('configureAmsSlot.kProfilesUnread')}
        </p>
      ) : selectedPresetId ? (
        <p className="text-sm text-bambu-gray italic py-2">
          {t('configureAmsSlot.noMatchingKProfiles')}
        </p>
      ) : (
        <span className="inline-block text-xs px-2 py-1 rounded bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400 border border-amber-300 dark:border-amber-500/30">
          {t('configureAmsSlot.selectFilamentFirst')}
        </span>
      )}
      {value && (
        <p className="text-xs text-bambu-green mt-1">
          {t('configureAmsSlot.kFromCalibration', { value: value.k_value })}
        </p>
      )}
    </div>
  );
}
