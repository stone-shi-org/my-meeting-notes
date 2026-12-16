import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DiarizationSettingsPage } from '../SettingsPage';
import type { SettingEntry } from '@/types/api';

vi.mock('@/lib/api', () => ({
  api: { get: vi.fn(), post: vi.fn(), del: vi.fn(), patch: vi.fn(), put: vi.fn() },
}));

vi.mock('@/hooks/useAuth', () => ({
  useAuth: () => ({ user: { id: 1, username: 'admin', is_admin: true }, isAdmin: true }),
}));

const { api } = await import('@/lib/api');

const PYANNOTE_SETTINGS: Record<string, SettingEntry> = {
  diarization_backend: { value: 'pyannote_ai', type: 'str', is_secret: false, overridden: true },
  pyannote_ai_api_key: { value: '••••1234', type: 'str', is_secret: true, overridden: true },
  pyannote_ai_model: { value: 'precision-2', type: 'str', is_secret: false, overridden: false },
  pyannote_ai_transcribe_model: {
    value: 'parakeet-tdt-0.6b-v3',
    type: 'str',
    is_secret: false,
    overridden: false,
  },
  diarize_only: { value: false, type: 'bool', is_secret: false, overridden: false },
};

const SELF_HOSTED_SETTINGS: Record<string, SettingEntry> = {
  diarization_backend: { value: 'live_stt', type: 'str', is_secret: false, overridden: false },
  diarization_url: {
    value: 'http://diarization.test/v1/audio/diarization',
    type: 'str',
    is_secret: false,
    overridden: false,
  },
  diarization_api_key: { value: '', type: 'str', is_secret: true, overridden: false },
  diarization_model: { value: 'vibevoice-cpp-asr', type: 'str', is_secret: false, overridden: false },
  diarization_timeout_sec: { value: 1800, type: 'int', is_secret: false, overridden: false },
  diarization_503_max_retries: { value: 3, type: 'int', is_secret: false, overridden: false },
  diarize_seconds_per_audio_second: { value: 0.3, type: 'float', is_secret: false, overridden: false },
  diarize_chunk_enabled: { value: false, type: 'bool', is_secret: false, overridden: false },
  diarize_chunk_threshold_sec: { value: 3000, type: 'float', is_secret: false, overridden: false },
  diarize_chunk_size_sec: { value: 1500, type: 'float', is_secret: false, overridden: false },
  diarize_only: { value: false, type: 'bool', is_secret: false, overridden: false },
  transcribe_url: { value: '', type: 'str', is_secret: false, overridden: false },
  transcribe_api_key: { value: '', type: 'str', is_secret: true, overridden: false },
  transcribe_model: { value: '', type: 'str', is_secret: false, overridden: false },
  transcribe_timeout_sec: { value: 1800, type: 'int', is_secret: false, overridden: false },
};

function renderPage(settings: Record<string, SettingEntry> = PYANNOTE_SETTINGS) {
  vi.mocked(api.get).mockImplementation((url: string) => {
    if (url === '/settings') return Promise.resolve({ settings });
    if (url === '/diarization/models' || url === '/transcribe/models') {
      return Promise.resolve({ models: [], error: null });
    }
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });

  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  return render(
    <QueryClientProvider client={client}>
      <DiarizationSettingsPage />
    </QueryClientProvider>,
  );
}

describe('DiarizationSettingsPage - pyannote.ai models', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('offers precision-3, precision-2, and community-1 for pyannote.ai diarization model and saves precision-3', async () => {
    const user = userEvent.setup();
    vi.mocked(api.put).mockResolvedValue({});

    renderPage();

    const modelSelect = await screen.findByLabelText('Diarization model');
    const options = Array.from((modelSelect as HTMLSelectElement).options).map((o) => o.value);
    expect(options).toEqual(['precision-3', 'precision-2', 'community-1']);

    const transcribeSelect = screen.getByLabelText('Transcription model') as HTMLSelectElement;
    const transcribeOptions = Array.from(transcribeSelect.options).map((o) => o.value);
    expect(transcribeOptions).toEqual(['parakeet-tdt-0.6b-v3', 'faster-whisper-large-v3-turbo']);

    await user.selectOptions(modelSelect, 'precision-3');
    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith('/settings', {
        values: { pyannote_ai_model: 'precision-3' },
      });
    });
  });
});

describe('DiarizationSettingsPage - self-hosted chunking setting', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('defaults chunking to off, disables threshold/size until turned on, and saves the toggle', async () => {
    const user = userEvent.setup();
    vi.mocked(api.put).mockResolvedValue({});

    renderPage(SELF_HOSTED_SETTINGS);

    const chunkToggle = (await screen.findByLabelText(
      'Split long recordings into chunks',
    )) as HTMLSelectElement;
    const thresholdInput = screen.getByLabelText('Chunk if longer than (seconds)');
    const sizeInput = screen.getByLabelText('Chunk size (seconds)');

    expect(chunkToggle.value).toBe('false');
    expect(thresholdInput).toBeDisabled();
    expect(sizeInput).toBeDisabled();
    expect(
      screen.getAllByText('Unused while "Split long recordings into chunks" is off.').length,
    ).toBe(2);

    await user.selectOptions(chunkToggle, 'true');

    expect(thresholdInput).not.toBeDisabled();
    expect(sizeInput).not.toBeDisabled();

    await user.clear(thresholdInput);
    await user.type(thresholdInput, '2400');
    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith('/settings', {
        values: {
          diarize_chunk_enabled: 'true',
          diarize_chunk_threshold_sec: '2400',
        },
      });
    });
  });

  it('disables all three chunk settings while Diarization only is enabled', async () => {
    renderPage({
      ...SELF_HOSTED_SETTINGS,
      diarize_only: { value: true, type: 'bool', is_secret: false, overridden: true },
      diarize_chunk_enabled: { value: true, type: 'bool', is_secret: false, overridden: true },
    });

    const chunkToggle = await screen.findByLabelText('Split long recordings into chunks');
    const thresholdInput = screen.getByLabelText('Chunk if longer than (seconds)');
    const sizeInput = screen.getByLabelText('Chunk size (seconds)');

    expect(chunkToggle).toBeDisabled();
    expect(thresholdInput).toBeDisabled();
    expect(sizeInput).toBeDisabled();
  });
});
