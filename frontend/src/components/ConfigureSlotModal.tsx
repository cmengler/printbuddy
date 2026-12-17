import type { ComponentProps } from 'react';
import { ConfigureAmsSlotModal } from './ConfigureAmsSlotModal';
import { ConfigureSnapmakerSlotModal } from './ConfigureSnapmakerSlotModal';

type ConfigureSlotModalProps = ComponentProps<typeof ConfigureAmsSlotModal> & {
  snapmaker?: boolean;
};

/** Picks the slot dialog for this printer. The AMS dialog is unchanged. */
export function ConfigureSlotModal({ snapmaker = false, ...props }: ConfigureSlotModalProps) {
  if (snapmaker) return <ConfigureSnapmakerSlotModal {...props} />;
  return <ConfigureAmsSlotModal {...props} />;
}
