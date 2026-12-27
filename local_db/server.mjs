// A small local Postgres for development and tests, so nothing has to be installed.
// Started by app/local_db.py when DATABASE_URL is empty. Production uses Supabase instead.
import { PGlite } from '@electric-sql/pglite';
import { PGLiteSocketServer } from '@electric-sql/pglite-socket';

const [, , port, folder] = process.argv;
const db = await PGlite.create(folder);
await new PGLiteSocketServer({ db, port: Number(port), host: '127.0.0.1', maxConnections: 5 }).start();
console.log('ready');

// Python holds our stdin open. When Python ends, for any reason, stdin closes and we stop too.
process.stdin.resume();
process.stdin.on('end', async () => { await db.close(); process.exit(0); });
