from database.connection import run_query


def set_technician_online(user_id, online):
    run_query(
        "UPDATE technicians SET is_online = %s, last_seen = NOW() WHERE technician_id = %s",
        (1 if online else 0, user_id)
    )


def technician_online(user_id):
    """True only if the technician is marked online AND was seen in the last 3 minutes."""
    row = run_query(
        """SELECT (is_online = 1 AND last_seen >= NOW() - INTERVAL 3 MINUTE) AS online
           FROM technicians WHERE technician_id = %s""",
        (user_id,), fetch_one=True
    )
    return bool(row and row["online"])
