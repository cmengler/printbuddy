/**
 * Snapmaker U1 slot dialog: no K profile, no reset, and the save
 * carries the preset's brand and variant.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { ConfigureSnapmakerSlotModal } from '../../components/ConfigureSnapmakerSlotModal';
import { api } from '../../api/client';

vi.mock('../../api/client', () => ({
  api: {
    getCloudSettings: vi.fn(),
    getKProfiles: vi.fn(),
    configureAmsSlot: vi.fn(),
    getCloudSettingDetail: vi.fn(),
    saveSlotPreset: vi.fn(),
    getSettings: vi.fn().mockResolvedValue({}),
    getSlicerPrinterModels: vi.fn().mockResolvedValue({}),
    getLocalPresets: vi.fn(),
    getBuiltinFilaments: vi.fn(),
    orcaCloudListProfiles: vi.fn(),
    getColorCatalog: vi.fn(),
    getSlotSpoolDefaults: vi.fn(),
    getPrinterStatus: vi.fn(),
  },
}));

const mocked = api as unknown as Record<string, ReturnType<typeof vi.fn>>;

describe('ConfigureSnapmakerSlotModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Element.prototype.scrollIntoView = vi.fn();
    mocked.getCloudSettings.mockResolvedValue({
      filament: [{
        setting_id: 'GFSL05_09',
        name: 'Bambu PLA Basic @BBL X1C',
        filament_id: 'GFL05',
      }],
    });
    mocked.getLocalPresets.mockResolvedValue({ filament: [] });
    mocked.orcaCloudListProfiles.mockResolvedValue({ filament: [], printer: [], process: [] });
    mocked.getBuiltinFilaments.mockResolvedValue([]);
    mocked.getColorCatalog.mockResolvedValue([]);
    mocked.getSlicerPrinterModels.mockResolvedValue({});
    mocked.getSlotSpoolDefaults.mockResolvedValue(null);
    mocked.configureAmsSlot.mockResolvedValue({ success: true, tray_info_idx: 'GFL05' });
    mocked.saveSlotPreset.mockResolvedValue({ success: true });
  });

  it('sends the preset brand and variant without a K profile or a reset', async () => {
    const user = userEvent.setup();
    render(
      <ConfigureSnapmakerSlotModal
        isOpen
        onClose={vi.fn()}
        printerId={4}
        nozzleDiameter="0.4"
        slotInfo={{
          amsId: 0,
          trayId: 1,
          trayType: 'PLA',
          trayColor: 'FF0000',
          savedPresetId: 'GFSL05_09',
        }}
      />,
    );

    await screen.findByText('Bambu PLA Basic @BBL X1C');
    expect(screen.queryByRole('button', { name: /Reset Slot/i })).toBeNull();
    expect(screen.queryByText(/K Profile/)).toBeNull();
    expect(mocked.getKProfiles).not.toHaveBeenCalled();

    const configure = screen.getByRole('button', { name: /Configure Slot/i });
    await waitFor(() => expect(configure).toBeEnabled());
    await user.click(configure);

    await waitFor(() => expect(mocked.configureAmsSlot).toHaveBeenCalled());
    const payload = mocked.configureAmsSlot.mock.calls[0][3];
    expect(payload.vendor).toBe('Bambu');
    expect(payload.subtype).toBe('Basic');
    expect(mocked.saveSlotPreset).toHaveBeenCalledWith(
      4, 0, 1, 'GFSL05_09', 'Bambu PLA Basic', 'cloud', 'GFL05',
    );
  });
});
