import { useState } from 'react';
import { askOmniGPT, configureOmnis, disconnectOmnis, verifyOmnisIdentity } from './services/api';

export default function App() {
  const [baseUrl, setBaseUrl] = useState(import.meta.env.VITE_OMNIS_API_BASE_URL || '');
  const [tenantId, setTenantId] = useState('');
  const [credential, setCredential] = useState('');
  const [connected, setConnected] = useState(false);
  const [input, setInput] = useState('');
  const [response, setResponse] = useState('Connect to your OMNIS tenant to begin.');
  const [loading, setLoading] = useState(false);

  const connect = async () => {
    if (loading) return;
    setLoading(true);
    try {
      configureOmnis({ baseUrl, tenantId, credential });
      const identity = await verifyOmnisIdentity();
      setConnected(true);
      setCredential('');
      setResponse(`Verified tenant session for ${identity.display_name || identity.email || 'your OMNIS account'}.`);
    } catch (error) {
      disconnectOmnis();
      setConnected(false);
      setCredential('');
      setResponse(error.message);
    } finally {
      setLoading(false);
    }
  };

  const disconnect = () => {
    disconnectOmnis();
    setConnected(false);
    setCredential('');
    setTenantId('');
    setResponse('Disconnected. The in-memory credential has been cleared.');
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!input.trim() || !connected || loading) return;
    setLoading(true);
    try {
      setResponse(await askOmniGPT(input));
      setInput('');
    } catch (error) {
      if (error.message?.startsWith('OMNIS rejected')) setConnected(false);
      setResponse(error.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="min-h-screen bg-gray-900 text-white p-6 flex flex-col items-center justify-center">
      <section className="w-full max-w-xl space-y-4">
        <h1 className="text-3xl font-bold">OmniGPT Assistant</h1>
        <div className="rounded bg-gray-800 p-4 space-y-3">
          <h2 className="text-lg font-semibold">OMNIS tenant connection</h2>
          <label className="block text-sm">API base URL
            <input className="mt-1 w-full rounded p-2 text-black" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://api.example.com" disabled={connected} />
          </label>
          <label className="block text-sm">Tenant UUID
            <input className="mt-1 w-full rounded p-2 text-black" value={tenantId} onChange={(e) => setTenantId(e.target.value)} placeholder="Tenant UUID" disabled={connected} />
          </label>
          <label className="block text-sm">Tenant API credential
            <input className="mt-1 w-full rounded p-2 text-black" type="password" value={credential} onChange={(e) => setCredential(e.target.value)} placeholder="omnis_live_..." disabled={connected} autoComplete="off" />
          </label>
          {connected ? (
            <button className="rounded bg-gray-600 px-4 py-2" onClick={disconnect}>Disconnect</button>
          ) : (
            <button className="rounded bg-blue-600 px-4 py-2 disabled:opacity-50" onClick={connect} disabled={loading || !baseUrl || !tenantId || !credential}>{loading ? 'Verifying...' : 'Connect'}</button>
          )}
        </div>
        <form onSubmit={handleSubmit} className="space-y-3">
          <textarea className="w-full rounded p-4 text-black resize-none" rows={4} value={input} placeholder="Ask your OMNIS assistant..." onChange={(e) => setInput(e.target.value)} disabled={!connected || loading} />
          <button className="rounded bg-blue-600 px-6 py-2 disabled:opacity-50" type="submit" disabled={!connected || loading || !input.trim()}>{loading ? 'Thinking...' : 'Ask OmniGPT'}</button>
        </form>
        <div className="rounded bg-gray-800 p-4 whitespace-pre-wrap break-words" role="status" aria-live="polite">{response}</div>
        <p className="text-xs text-gray-400">Messages are processed by your configured OMNIS backend and its operator-managed inference provider. Credentials are not persisted by this page.</p>
      </section>
    </main>
  );
}
