-- Run on an empty test database after 001_core.sql. All fixtures are rolled back.
BEGIN;
INSERT INTO accounts(id,auth_subject) VALUES ('mom','s1'),('teacher','s2'),('grandma','s3');
INSERT INTO families VALUES ('home','A'),('other','B');
INSERT INTO family_members(id,family_id,account_id,is_admin) VALUES
 ('m1','home','mom',true),('m2','home','grandma',false),('m3','other','teacher',true);
INSERT INTO children VALUES ('a','home','A'),('b','home','B'),('c','other','C');
INSERT INTO child_access VALUES ('m1','a','home','guardian'),('m1','b','home','guardian'),
 ('m2','a','home','companion'),('m3','c','other','guardian');
INSERT INTO devices(id,bootstrap_ref) VALUES ('d1','ref1'),('d2','ref2');
INSERT INTO device_bindings(id,device_id,family_id) VALUES ('bind1','d1','home'),('bind2','d2','home');
INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES
 ('p1','bind1','a','home'),('p2','bind1','b','home'),('p3','bind2','a','home');
INSERT INTO classrooms VALUES ('k1',NULL,'A'),('k2',NULL,'B');
INSERT INTO teaching(id,account_id,class_id,role) VALUES ('t','teacher','k1','lead');
INSERT INTO enrollments VALUES ('e1','a','k1','active'),('e2','b','k2','active');
INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
 VALUES ('g','e1','a','k1','task_feedback','mom'),('q','e1','a','k1','question_text','mom');
INSERT INTO story_packs VALUES ('pack','boat','zh-1',1,'boat/1');
INSERT INTO tasks(id,class_id) VALUES ('task','k1');
INSERT INTO task_revisions VALUES ('task',1,'k1','t','pack','{}');
INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
 VALUES ('job','task',1,'pack','k1','a','e1','g');
INSERT INTO deliveries VALUES ('r1','job','p1','a','pack','ready'),('r2','job','p3','a','pack','queued');
INSERT INTO reading_sessions VALUES ('s','p1','a','pack','job',now(),NULL),('free','p2','b','pack',NULL,now(),NULL);
INSERT INTO reading_events(device_id,event_id,session_id,profile_id,seq,kind,occurred_at,payload)
 VALUES ('d1','evt','s','p1',1,'started',now(),'{}');

DO $$
BEGIN
    IF (SELECT count(*) FROM teaching_progress WHERE teacher_account_id='teacher') <> 1 THEN
        RAISE EXCEPTION 'expected one assignment, independent of two deliveries';
    END IF;
    BEGIN
        INSERT INTO device_bindings(id,device_id,family_id) VALUES ('bad','d1','other');
        RAISE EXCEPTION 'duplicate active binding allowed';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    BEGIN
        INSERT INTO child_access VALUES ('m2','c','home','guardian');
        RAISE EXCEPTION 'cross-family access allowed';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    BEGIN
        INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('bad','bind1','c','home');
        RAISE EXCEPTION 'cross-family profile allowed';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    BEGIN
        INSERT INTO reading_sessions VALUES ('bad','p2','b','pack','job',now(),NULL);
        RAISE EXCEPTION 'sibling assignment allowed';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    BEGIN
        INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
          VALUES ('bad','task',1,'pack','k1','b','e2','g');
        RAISE EXCEPTION 'other classroom assignment allowed';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    BEGIN
        UPDATE assignments SET feedback_grant_id='q' WHERE id='job';
        RAISE EXCEPTION 'wrong consent purpose allowed';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    BEGIN
        INSERT INTO reading_events VALUES ('d2','wrong','s','p1',2,'progress',now(),now(),'{}');
        RAISE EXCEPTION 'foreign source device allowed';
    EXCEPTION WHEN check_violation THEN NULL; END;
    BEGIN
        INSERT INTO reading_events VALUES ('d1','evt','s','p1',2,'progress',now(),now(),'{}');
        RAISE EXCEPTION 'duplicate id accepted';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    BEGIN
        INSERT INTO reading_events VALUES ('d1','evt2','s','p1',1,'progress',now(),now(),'{}');
        RAISE EXCEPTION 'duplicate seq accepted';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    UPDATE teaching SET ended_at=now() WHERE id='t';
    IF EXISTS (SELECT FROM teaching_progress) THEN RAISE EXCEPTION 'former teacher visibility'; END IF;
    INSERT INTO teaching(id,account_id,class_id,role) VALUES ('t2','teacher','k1','lead');
    UPDATE class_grants SET revoked_at=now() WHERE id='g';
    INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
       VALUES ('g2','e1','a','k1','task_feedback','mom');
    IF EXISTS (SELECT FROM teaching_progress) THEN RAISE EXCEPTION 'revoked grant resurrected'; END IF;
    UPDATE assignments SET feedback_grant_id='g2' WHERE id='job';
    IF NOT EXISTS (SELECT FROM teaching_progress) THEN RAISE EXCEPTION 'explicit new grant missing'; END IF;
    UPDATE enrollments SET status='ended' WHERE id='e1';
    INSERT INTO enrollments VALUES ('e3','a','k1','active');
    IF EXISTS (SELECT FROM teaching_progress) THEN RAISE EXCEPTION 'old enrollment resurfaced'; END IF;
    UPDATE device_profiles SET ended_at=now() WHERE id='p3';
    BEGIN
        INSERT INTO reading_sessions VALUES ('denied','p3','a','pack',NULL,now(),NULL);
        RAISE EXCEPTION 'disabled profile allowed';
    EXCEPTION WHEN check_violation THEN NULL; END;
    UPDATE device_bindings SET ended_at=now() WHERE id='bind1';
    UPDATE devices SET state='wipe_pending' WHERE id='d1';
    BEGIN
        INSERT INTO device_bindings(id,device_id,family_id) VALUES ('early','d1','other');
        RAISE EXCEPTION 'rebound without wipe';
    EXCEPTION WHEN check_violation THEN NULL; END;
    UPDATE devices SET state='ready' WHERE id='d1';
    INSERT INTO device_bindings(id,device_id,family_id) VALUES ('bind3','d1','other');
    BEGIN
        INSERT INTO reading_events VALUES ('d1','late','s','p1',2,'progress',now(),now(),'{}');
        RAISE EXCEPTION 'old queue accepted after rebind';
    EXCEPTION WHEN check_violation THEN NULL; END;
    IF (SELECT count(*) FROM reading_events) <> 1 THEN RAISE EXCEPTION 'unexpected event count'; END IF;
END $$;
ROLLBACK;
