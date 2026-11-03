"""Policy-bound Browser candidate; selection remains disabled in production."""
import hashlib
from pathlib import Path

from .browser_composite import CompositeBrowser, PROFILE as FIXED_PROFILE, ONLINE_COMMAND, proxy_program
from .browser_egress import target_url
from .browser_policy import normalize,PolicyDenied

PROFILE=FIXED_PROFILE|{'profile_ref':'browser-chromium-https-policy-v1'}
IMPLEMENTATION='browser-managed-https-v1'
NAVIGATION=ONLINE_COMMAND.replace("post('/url',{'url':'https://example.com/'})","post('/url',{'url':sys.argv[2]})")
compile(NAVIGATION,'<policy-browser-navigation>','exec')


class PublishedBrowser(CompositeBrowser):
    profile=PROFILE

    @property
    def implementation_sha256(self):
        raw=super().implementation_sha256.encode()+Path(__file__).read_bytes()+Path(__file__).with_name('browser_policy.py').read_bytes()
        return 'sha256:'+hashlib.sha256(raw).hexdigest()

    def configuration(self,row):
        return {'browser_policy':normalize(row.get('browser_policy'))}

    def proxy_service(self,bind,peer,*,row=None):
        return proxy_program(bind,peer,self.configuration(row)['browser_policy']['allowed_hosts'])

    def validate_resource(self,row):
        journal=self.load(row)
        if journal is None or journal.get('configuration')!=self.configuration(row):
            raise ValueError('Published Browser policy differs from its frozen lease')

    def validate_target(self,row,target):
        self.validate_resource(row)
        try:return target_url(target,self.configuration(row)['browser_policy']['allowed_hosts'])
        except ValueError:raise PolicyDenied('URL is not allowed by the publication') from None

    def navigate(self,row,target):
        self.validate_target(row,target)
        return self._command(row,'navigate_fixture',NAVIGATION,target)

    def command(self,row,operation):
        if operation=='navigate_fixture':raise ValueError('Published Browser requires an authorized URL')
        if operation=='extract_fixture':self.validate_resource(row)
        result=super().command(row,operation)
        if operation=='extract_fixture':self.validate_target(row,result.get('url'))
        return result
