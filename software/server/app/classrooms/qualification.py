"""Teacher eligibility is provisioned independently of application login."""


def require_teacher_qualification(cur, account_id, denied):
    cur.execute("""SELECT account_id FROM teacher_qualifications
                   WHERE account_id=%s AND revoked_at IS NULL FOR SHARE""", (account_id,))
    if cur.fetchone() is None:
        raise denied()
