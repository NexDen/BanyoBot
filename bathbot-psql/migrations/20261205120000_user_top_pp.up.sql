-- pp of each user's top score, recorded whenever their top scores are retrieved
CREATE TABLE IF NOT EXISTS osu_user_top_pp (
    user_id     INT4 NOT NULL,
    gamemode    INT2 NOT NULL,
    pp          FLOAT4 NOT NULL,
    last_update TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, gamemode)
);
