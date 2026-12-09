from sqlalchemy import select

from app.db import Audit, ExportJob, Submission, Supervision, Version, now


def test_audit_reads_follow_current_scope_including_mixed_export(app_env):
    app, clients, ids = app_env
    with app.state.sessions.begin() as session:
        versions, manifest = [], []
        for owner in ('student1', 'student2'):
            sub = Submission(kind='paper', student_id=ids[owner], reviewer_id=ids['teacher'])
            session.add(sub)
            session.flush()
            version = Version(submission_id=sub.id, number=1, snapshot={})
            session.add(version)
            session.flush()
            sub.current_version_id = version.id
            versions.append(version.id)
            manifest.append({'submission_id': sub.id})
            session.add(Audit(actor_id=ids['teacher'], action='review.approved', object_id=version.id))
        export = ExportJob(requested_by=ids['teacher'], manifest=manifest, expires_at=now())
        session.add(export)
        session.flush()
        export_id = export.id
        session.add(Audit(actor_id=ids['teacher'], action='export.requested', object_id=export_id))

    def events(actor):
        response = clients[actor].get('/api/v1/audit-logs')
        assert response.status_code == 200
        return {(row['action'], row['object_id']) for row in response.json()}

    revoked, retained = [('review.approved', ident) for ident in versions]
    download = ('export.requested', export_id)
    assert {revoked, retained, download} <= events('teacher')
    with app.state.sessions.begin() as session:
        grant = session.scalar(select(Supervision).where(
            Supervision.teacher_id == ids['teacher'], Supervision.student_id == ids['student1']
        ))
        grant.valid_to = now()
    visible = events('teacher')
    assert not {revoked, download} & visible
    assert {retained, ('login', ids['teacher'])} <= visible
    assert {revoked, retained} <= events('manager')
