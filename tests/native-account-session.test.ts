import {test} from 'node:test';
import assert from 'node:assert/strict';
import {nativeAccountSessionSchema,nativeSessionMessages} from '../shared/native-account-session.js';
test('account-session diagnostics accept enums and reject account identifiers, secrets and arbitrary text',()=>{
 assert.deepEqual(nativeAccountSessionSchema.parse({state:'paused',reason:'other_account'}),{state:'paused',reason:'other_account'});
 for(const value of [{state:'ready',reason:'wxid_personal'},{state:'paused',reason:'other_account',account:'daily-account'},{state:'paused',reason:'token=synthetic-private-credential'}])assert.equal(nativeAccountSessionSchema.safeParse(value).success,false);
});
test('every account-session reason has an operator instruction',()=>{
 for(const reason of nativeAccountSessionSchema.shape.reason.options)assert(nativeSessionMessages[reason]?.length>10,reason);
});
