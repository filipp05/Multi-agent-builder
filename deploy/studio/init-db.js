// Runs only when the Mongo volume is first created.
const chat = db.getSiblingDB('LibreChat');
chat.createUser({
  user: 'chat',
  pwd: process.env.CHAT_DB_PASSWORD,
  roles: [{role: 'readWrite', db: 'LibreChat'}],
});
