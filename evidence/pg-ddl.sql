-- 由 scripts/collect_evidence.py 调用 pg_dump --schema-only 生成
--
-- PostgreSQL database dump
--

-- Dumped from database version 16.9
-- Dumped by pg_dump version 16.9

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: alembic_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alembic_version (
    version_num character varying(32) NOT NULL
);


--
-- Name: domain_event; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.domain_event (
    id uuid NOT NULL,
    event_type character varying(64) NOT NULL,
    aggregate_type character varying(64) NOT NULL,
    aggregate_id uuid NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    dedupe_key character varying(200) NOT NULL,
    status character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    dispatched_at timestamp with time zone,
    CONSTRAINT ck_domain_event_ck_domain_event_status CHECK (((status)::text = ANY ((ARRAY['pending'::character varying, 'dispatched'::character varying, 'failed'::character varying])::text[])))
);


--
-- Name: podcast_episode; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.podcast_episode (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    site_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by character varying(64),
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    show_id uuid NOT NULL,
    slug character varying(120) NOT NULL,
    title character varying(200) NOT NULL,
    guest_display_name character varying(120) DEFAULT ''::character varying NOT NULL,
    status character varying(16) DEFAULT 'draft'::character varying NOT NULL,
    first_published_at timestamp with time zone,
    published_at timestamp with time zone,
    unpublished_at timestamp with time zone,
    publish_seq integer DEFAULT 0 NOT NULL,
    CONSTRAINT ck_podcast_episode_ck_podcast_episode_publish_seq CHECK ((publish_seq >= 0)),
    CONSTRAINT ck_podcast_episode_ck_podcast_episode_status CHECK (((status)::text = ANY ((ARRAY['draft'::character varying, 'scheduled'::character varying, 'published'::character varying, 'unpublished'::character varying])::text[])))
);


--
-- Name: podcast_show; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.podcast_show (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    site_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by character varying(64),
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    slug character varying(80) NOT NULL,
    title character varying(120) NOT NULL,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    CONSTRAINT ck_podcast_show_ck_podcast_show_status CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'archived'::character varying])::text[])))
);


--
-- Name: podcast_subscription; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.podcast_subscription (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    site_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by character varying(64),
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    user_id uuid NOT NULL,
    openid character varying(64) NOT NULL,
    scope character varying(8) NOT NULL,
    show_id uuid,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    remaining_quota integer DEFAULT 0 NOT NULL,
    CONSTRAINT ck_podcast_subscription_ck_podcast_subscription_quota_n_e56a CHECK ((remaining_quota >= 0)),
    CONSTRAINT ck_podcast_subscription_ck_podcast_subscription_scope CHECK (((scope)::text = ANY ((ARRAY['show'::character varying, 'all'::character varying])::text[]))),
    CONSTRAINT ck_podcast_subscription_ck_podcast_subscription_scope_show_id CHECK (((((scope)::text = 'show'::text) AND (show_id IS NOT NULL)) OR (((scope)::text = 'all'::text) AND (show_id IS NULL)))),
    CONSTRAINT ck_podcast_subscription_ck_podcast_subscription_status CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'unsubscribed'::character varying])::text[])))
);


--
-- Name: push_batch; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.push_batch (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    site_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by character varying(64),
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    episode_id uuid NOT NULL,
    total integer DEFAULT 0 NOT NULL,
    sent integer DEFAULT 0 NOT NULL,
    failed integer DEFAULT 0 NOT NULL,
    skipped integer DEFAULT 0 NOT NULL,
    cancelled integer DEFAULT 0 NOT NULL,
    status character varying(16) DEFAULT 'running'::character varying NOT NULL,
    trigger_source character varying(32) DEFAULT 'state_machine'::character varying NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    CONSTRAINT ck_push_batch_ck_push_batch_counters_non_negative CHECK (((total >= 0) AND (sent >= 0) AND (failed >= 0) AND (skipped >= 0) AND (cancelled >= 0))),
    CONSTRAINT ck_push_batch_ck_push_batch_counters_within_total CHECK (((((sent + failed) + skipped) + cancelled) <= total)),
    CONSTRAINT ck_push_batch_ck_push_batch_status CHECK (((status)::text = ANY ((ARRAY['running'::character varying, 'completed'::character varying, 'partial'::character varying, 'cancelled'::character varying])::text[])))
);


--
-- Name: push_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.push_log (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    site_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by character varying(64),
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    episode_id uuid NOT NULL,
    user_id uuid NOT NULL,
    openid character varying(64) NOT NULL,
    batch_id uuid NOT NULL,
    subscription_id uuid,
    status character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    errcode integer,
    error_code character varying(48),
    detail text,
    page_path character varying(200),
    msgid character varying(64),
    first_attempt_at timestamp with time zone,
    finished_at timestamp with time zone,
    CONSTRAINT ck_push_log_ck_push_log_attempts CHECK ((attempts >= 0)),
    CONSTRAINT ck_push_log_ck_push_log_status CHECK (((status)::text = ANY ((ARRAY['pending'::character varying, 'sent'::character varying, 'failed'::character varying, 'skipped'::character varying, 'cancelled'::character varying])::text[])))
);


--
-- Name: alembic_version alembic_version_pkc; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);


--
-- Name: domain_event pk_domain_event; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.domain_event
    ADD CONSTRAINT pk_domain_event PRIMARY KEY (id);


--
-- Name: podcast_episode pk_podcast_episode; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.podcast_episode
    ADD CONSTRAINT pk_podcast_episode PRIMARY KEY (id);


--
-- Name: podcast_show pk_podcast_show; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.podcast_show
    ADD CONSTRAINT pk_podcast_show PRIMARY KEY (id);


--
-- Name: podcast_subscription pk_podcast_subscription; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.podcast_subscription
    ADD CONSTRAINT pk_podcast_subscription PRIMARY KEY (id);


--
-- Name: push_batch pk_push_batch; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_batch
    ADD CONSTRAINT pk_push_batch PRIMARY KEY (id);


--
-- Name: push_log pk_push_log; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_log
    ADD CONSTRAINT pk_push_log PRIMARY KEY (id);


--
-- Name: domain_event uq_domain_event_dedupe_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.domain_event
    ADD CONSTRAINT uq_domain_event_dedupe_key UNIQUE (dedupe_key);


--
-- Name: push_log uq_push_log_episode_user; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_log
    ADD CONSTRAINT uq_push_log_episode_user UNIQUE (episode_id, user_id);


--
-- Name: ix_domain_event_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_domain_event_pending ON public.domain_event USING btree (status, created_at);


--
-- Name: ix_podcast_episode_org_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_podcast_episode_org_id ON public.podcast_episode USING btree (org_id);


--
-- Name: ix_podcast_episode_show_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_podcast_episode_show_status ON public.podcast_episode USING btree (org_id, show_id, status);


--
-- Name: ix_podcast_show_org_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_podcast_show_org_id ON public.podcast_show USING btree (org_id);


--
-- Name: ix_podcast_subscription_org_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_podcast_subscription_org_id ON public.podcast_subscription USING btree (org_id);


--
-- Name: ix_podcast_subscription_show_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_podcast_subscription_show_status ON public.podcast_subscription USING btree (org_id, show_id, status);


--
-- Name: ix_push_batch_org_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_push_batch_org_id ON public.push_batch USING btree (org_id);


--
-- Name: ix_push_log_batch_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_push_log_batch_status ON public.push_log USING btree (batch_id, status);


--
-- Name: ix_push_log_episode_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_push_log_episode_status ON public.push_log USING btree (episode_id, status);


--
-- Name: ix_push_log_org_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_push_log_org_id ON public.push_log USING btree (org_id);


--
-- Name: uq_podcast_episode_slug_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_podcast_episode_slug_live ON public.podcast_episode USING btree (org_id, slug) WHERE (deleted_at IS NULL);


--
-- Name: uq_podcast_show_slug_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_podcast_show_slug_live ON public.podcast_show USING btree (org_id, slug) WHERE (deleted_at IS NULL);


--
-- Name: uq_podcast_subscription_user_all_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_podcast_subscription_user_all_live ON public.podcast_subscription USING btree (org_id, user_id) WHERE ((deleted_at IS NULL) AND ((scope)::text = 'all'::text));


--
-- Name: uq_podcast_subscription_user_show_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_podcast_subscription_user_show_live ON public.podcast_subscription USING btree (org_id, user_id, show_id) WHERE ((deleted_at IS NULL) AND ((scope)::text = 'show'::text));


--
-- Name: uq_push_batch_running_episode; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_push_batch_running_episode ON public.push_batch USING btree (episode_id) WHERE ((status)::text = 'running'::text);


--
-- Name: podcast_episode fk_podcast_episode_show_id_podcast_show; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.podcast_episode
    ADD CONSTRAINT fk_podcast_episode_show_id_podcast_show FOREIGN KEY (show_id) REFERENCES public.podcast_show(id);


--
-- Name: podcast_subscription fk_podcast_subscription_show_id_podcast_show; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.podcast_subscription
    ADD CONSTRAINT fk_podcast_subscription_show_id_podcast_show FOREIGN KEY (show_id) REFERENCES public.podcast_show(id);


--
-- Name: push_batch fk_push_batch_episode_id_podcast_episode; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_batch
    ADD CONSTRAINT fk_push_batch_episode_id_podcast_episode FOREIGN KEY (episode_id) REFERENCES public.podcast_episode(id);


--
-- Name: push_log fk_push_log_batch_id_push_batch; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_log
    ADD CONSTRAINT fk_push_log_batch_id_push_batch FOREIGN KEY (batch_id) REFERENCES public.push_batch(id);


--
-- Name: push_log fk_push_log_episode_id_podcast_episode; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_log
    ADD CONSTRAINT fk_push_log_episode_id_podcast_episode FOREIGN KEY (episode_id) REFERENCES public.podcast_episode(id);


--
-- Name: push_log fk_push_log_subscription_id_podcast_subscription; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_log
    ADD CONSTRAINT fk_push_log_subscription_id_podcast_subscription FOREIGN KEY (subscription_id) REFERENCES public.podcast_subscription(id);


--
-- PostgreSQL database dump complete
--

