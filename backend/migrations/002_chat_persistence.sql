ALTER TABLE messages ADD COLUMN sequence_no bigint GENERATED ALWAYS AS IDENTITY;
CREATE UNIQUE INDEX messages_chat_sequence ON messages(chat_id, sequence_no);

CREATE TABLE chat_turns (
    chat_id uuid NOT NULL,
    user_id uuid NOT NULL,
    interrupt_id text NOT NULL CHECK (interrupt_id <> ''),
    request jsonb NOT NULL CHECK (jsonb_typeof(request) = 'object'),
    reply jsonb NOT NULL CHECK (jsonb_typeof(reply) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, interrupt_id),
    FOREIGN KEY (chat_id, user_id) REFERENCES chats(id, user_id)
);

CREATE TABLE chat_launches (
    chat_id uuid PRIMARY KEY,
    user_id uuid NOT NULL,
    interrupt_id text NOT NULL CHECK (interrupt_id <> ''),
    request_id text NOT NULL UNIQUE CHECK (length(request_id) BETWEEN 1 AND 64),
    plan jsonb NOT NULL CHECK (jsonb_typeof(plan) = 'object'),
    review jsonb NOT NULL CHECK (jsonb_typeof(review) = 'object'),
    resource_id uuid UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    accepted_at timestamptz,
    FOREIGN KEY (chat_id, user_id) REFERENCES chats(id, user_id),
    CHECK ((resource_id IS NULL) = (accepted_at IS NULL))
);
