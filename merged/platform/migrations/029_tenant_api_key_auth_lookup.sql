-- Authenticate tenant credentials through a narrowly scoped SECURITY DEFINER
-- function. api_credential and tenant_membership both FORCE RLS; the runtime
-- role cannot know the principal_id until after the credential is validated.
--
-- The migration owner must have BYPASSRLS. The function is owned by that role,
-- has a fixed search_path, returns only the authenticated identity projection,
-- and is executable only by the configured runtime role.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = current_user AND rolbypassrls
    ) THEN
        RAISE EXCEPTION
            'migration 029 requires a BYPASSRLS migration owner for the SECURITY DEFINER authentication function';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION omnis.authenticate_api_credential(
    p_token_digest TEXT,
    p_tenant_id UUID,
    p_token_prefix TEXT
)
RETURNS TABLE (
    tenant_id UUID,
    principal_id UUID,
    email TEXT,
    display_name TEXT,
    role TEXT,
    token_prefix TEXT
)
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, omnis
SET row_security = off
AS $function$
    SELECT t.tenant_id, p.principal_id, p.email, p.display_name,
           m.role, c.token_prefix
    FROM omnis.api_credential AS c
    JOIN omnis.principal AS p ON p.principal_id = c.principal_id
    JOIN omnis.tenant_membership AS m
      ON m.principal_id = p.principal_id AND m.tenant_id = c.tenant_id
    JOIN omnis.tenant AS t ON t.tenant_id = c.tenant_id
    WHERE c.token_digest::TEXT = p_token_digest
      AND c.tenant_id = p_tenant_id
      AND t.tenant_id = p_tenant_id
      AND c.token_prefix = p_token_prefix
      AND c.revoked_at IS NULL
      AND (c.expires_at IS NULL OR c.expires_at > now())
      AND p.status = 'active'
      AND m.status = 'active'
      AND t.status = 'active'
    LIMIT 1
$function$;

REVOKE ALL ON FUNCTION omnis.authenticate_api_credential(TEXT, UUID, TEXT) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'omnis_app') THEN
        EXECUTE 'GRANT EXECUTE ON FUNCTION omnis.authenticate_api_credential(TEXT, UUID, TEXT) TO omnis_app';
    END IF;
END;
$$;
