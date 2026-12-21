// Dedicated owner extension HTTP boundary. Never accepts MCP/health bearer as a scan grant.
import {V17OAuthError} from './v17_oauth.js';
import {metadata,verifyExtension,exchangeCode} from './extension_session.js';
import {scanOperation} from './extension_scan.mjs';
const safeError = new Set(['BACKEND_AUTH_NOT_CONFIGURED','INVALID_SCAN_REQUEST','INVALID_DAILY_RESULT','NATIVE_RESULT_RUN_ID_MISMATCH','NATIVE_DAILY_RUN_NOT_COMPLETED','RECEIPT_LOOKUP_RECONCILIATION_FAILED','SCAN_ID_MISMATCH','EXTENSION_ROUTE_NOT_FOUND','SCOPE_ROOT_COVERAGE_INVALID','SCOPE_ROOT_IDENTITY_CHANGED','SCOPE_CHILD_NOT_ROOT','SCOPE_CHILD_ID_INVALID','SCOPE_RUN_CACHE_BUSY']);
export async function extensionRequest({method,path,origin,bearer,readBody},config,{verify,exchange=exchangeCode,scan=scanOperation}={}){
 const response=(status,body)=>({status,body});
 if(!config)return response(503,{error:'EXTENSION_SCAN_NOT_ADMITTED',can_execute:false});
 if(origin&&origin!=='chrome-extension://'+config.extensionId)return response(403,{error:'EXTENSION_ORIGIN_DENIED',can_execute:false});
 try{
  if(method==='GET'&&path==='/v1/extension/session')return response(200,metadata(config));
  if(method==='POST'&&path==='/v1/extension/session')return response(200,await exchange(await readBody(),config,{verify}));
  await verifyExtension(bearer,config,verify);
  return response(200,await scan(method,path,method==='POST'?await readBody():undefined));
 }catch(error){
  if(error instanceof V17OAuthError)return response(error.status,{error:error.code,can_execute:false});
  return response(error?.message==='EXTENSION_ROUTE_NOT_FOUND'?404:503,{error:safeError.has(error?.message)?error.message:'EXTENSION_SCAN_HELD',can_execute:false});
 }
}
