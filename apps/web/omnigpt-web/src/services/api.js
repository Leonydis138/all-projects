import axios from 'axios';

let connection = null;
let conversationId = null;

/**
 * Keep tenant credentials in module memory only. Never place them in Vite
 * environment variables, localStorage, sessionStorage, URLs, or logs.
 */
export const configureOmnis = ({ baseUrl, tenantId, credential }) => {
  const suppliedBaseUrl = String(baseUrl || '').trim();
  let parsedBaseUrl;
  try { parsedBaseUrl = new URL(suppliedBaseUrl); } catch { throw new Error('Enter a valid OMNIS API URL.'); }
  if (parsedBaseUrl.protocol !== 'https:' || parsedBaseUrl.username || parsedBaseUrl.password || parsedBaseUrl.search || parsedBaseUrl.hash) {
    throw new Error('Use an HTTPS API URL without embedded credentials, query parameters, or fragments.');
  }
  const normalizedBaseUrl = parsedBaseUrl.href.replace(/\/+$/, '');
  const normalizedTenantId = String(tenantId || '').trim();
  const normalizedCredential = String(credential || '').trim();

  if (!normalizedBaseUrl || !/^https:\/\//i.test(normalizedBaseUrl)) {
    throw new Error('Enter the HTTPS URL of your OMNIS API.');
  }
  if (!normalizedTenantId || !normalizedCredential) {
    throw new Error('A tenant UUID and tenant API credential are required.');
  }

  connection = {
    baseUrl: normalizedBaseUrl,
    tenantId: normalizedTenantId,
    credential: normalizedCredential,
  };
  conversationId = null;
};

export const verifyOmnisIdentity = async () => {
  const api = client();
  try {
    const response = await api.get('/v1/identity/me');
    const identity = response.data;
    if (!identity?.tenant_id || identity.tenant_id.toLowerCase() !== connection.tenantId.toLowerCase()) {
      disconnectOmnis();
      throw new Error('The authenticated identity does not belong to the selected tenant.');
    }
    return identity;
  } catch (error) {
    if (error?.response?.status === 401 || error?.response?.status === 403) {
      disconnectOmnis();
      throw new Error('OMNIS rejected this tenant credential. Check the credential and tenant UUID.');
    }
    throw new Error(error?.response?.data?.detail || error?.message || 'Could not verify the OMNIS tenant session.');
  }
};

export const disconnectOmnis = () => {
  connection = null;
  conversationId = null;
};

const client = () => {
  if (!connection) {
    throw new Error('Connect to your OMNIS tenant before sending a message.');
  }

  return axios.create({
    baseURL: connection.baseUrl,
    timeout: 60000,
    headers: {
      Authorization: `Bearer ${connection.credential}`,
      'X-OMNIS-Tenant': connection.tenantId,
      'Content-Type': 'application/json',
    },
  });
};

export const askOmniGPT = async (prompt) => {
  const message = String(prompt || '').trim();
  if (!message) throw new Error('Enter a message first.');

  const api = client();

  try {
    if (!conversationId) {
      const created = await api.post('/v1/tenant/assistant/conversations', {
        title: message.slice(0, 80),
      });
      conversationId = created.data?.conversation?.conversation_id;
      if (!conversationId) {
        throw new Error('OMNIS did not return a conversation ID.');
      }
    }

    const response = await api.post(
      `/v1/tenant/assistant/conversations/${encodeURIComponent(conversationId)}/messages`,
      { message },
    );

    const data = response.data;
    const answer = data?.reply;

    if (typeof answer !== 'string' || !answer.trim()) {
      throw new Error('OMNIS returned an unexpected assistant response.');
    }
    return answer;
  } catch (error) {
    const status = error?.response?.status;
    if (status === 401 || status === 403) {
      disconnectOmnis();
      throw new Error('OMNIS rejected this tenant credential. Reconnect with a valid credential.');
    }
    throw new Error(
      error?.response?.data?.detail ||
      error?.message ||
      'The OMNIS request failed.',
    );
  }
};
