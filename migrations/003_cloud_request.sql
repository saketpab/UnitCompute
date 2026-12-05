ALTER TABLE chat_launches
    ADD COLUMN provider_mode text CHECK (provider_mode IN ('simulated', 'aws')),
    ADD COLUMN provider_request jsonb
        CHECK (jsonb_typeof(provider_request) = 'object'),
    ADD COLUMN prepared_at timestamptz,
    ADD CHECK ((provider_mode IS NULL) = (provider_request IS NULL)),
    ADD CHECK ((provider_mode IS NULL) = (prepared_at IS NULL));
