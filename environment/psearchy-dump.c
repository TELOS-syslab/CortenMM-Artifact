/* Dump logical Berkeley DB key/value records; callers sort the lines. */
#include <db.h>
#include <stdio.h>
#include <string.h>
int main(int argc, char **argv) {
    DB *db = NULL; DBC *cursor = NULL; DBT key, value; int err;
    if (argc != 2) return 2;
    if ((err = db_create(&db, NULL, 0))) goto fail;
    if ((err = db->open(db, NULL, argv[1], NULL, DB_UNKNOWN, DB_RDONLY, 0))) goto fail;
    if ((err = db->cursor(db, NULL, &cursor, 0))) goto fail;
    memset(&key, 0, sizeof(key)); memset(&value, 0, sizeof(value));
    while (!(err = cursor->get(cursor, &key, &value, DB_NEXT))) {
        for (unsigned i = 0; i < key.size; ++i) printf("%02x", ((unsigned char *)key.data)[i]);
        putchar(':');
        for (unsigned i = 0; i < value.size; ++i) printf("%02x", ((unsigned char *)value.data)[i]);
        putchar('\n');
    }
    if (err != DB_NOTFOUND) goto fail;
    cursor->close(cursor); db->close(db, 0); return 0;
fail:
    fprintf(stderr, "%s\n", db_strerror(err));
    if (cursor) cursor->close(cursor);
    if (db) db->close(db, 0);
    return 1;
}
