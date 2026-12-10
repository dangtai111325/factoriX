PRAGMA foreign_keys = ON;
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE file(path TEXT PRIMARY KEY, category TEXT NOT NULL, owner TEXT NOT NULL, tracked INTEGER NOT NULL,
                  digest TEXT, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
CREATE TABLE node(id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, path TEXT, line INTEGER, end INTEGER,
                  FOREIGN KEY(path) REFERENCES file(path));
CREATE TABLE edge(src TEXT NOT NULL, relation TEXT NOT NULL, dst TEXT NOT NULL, path TEXT, line INTEGER,
                  method TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
                  FOREIGN KEY(src) REFERENCES node(id), FOREIGN KEY(dst) REFERENCES node(id),
                  FOREIGN KEY(path) REFERENCES file(path), UNIQUE(src,relation,dst,path,line,method));
CREATE INDEX edge_src ON edge(src);
CREATE INDEX edge_dst ON edge(dst);
CREATE TABLE unresolved(path TEXT NOT NULL, line INTEGER, kind TEXT NOT NULL, name TEXT NOT NULL, reason TEXT NOT NULL,
                        FOREIGN KEY(path) REFERENCES file(path));
CREATE VIRTUAL TABLE search USING fts5(id UNINDEXED, name, path, kind, tokenize='unicode61 remove_diacritics 2');
