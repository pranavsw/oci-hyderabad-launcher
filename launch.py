import os, sys, uuid, re
from pathlib import Path
import oci

def main():
    e=os.environ
    cfg=dict(user=e['OCI_USER'],tenancy=e['OCI_TENANCY'],fingerprint=e['OCI_FINGERPRINT'],key_content=e['OCI_PRIVATE_KEY'],region='ap-hyderabad-1')
    oci.config.validate_config(cfg)
    ident=oci.identity.IdentityClient(cfg); c=oci.core.ComputeClient(cfg); n=oci.core.VirtualNetworkClient(cfg); b=oci.core.BlockstorageClient(cfg)
    root=cfg['tenancy']; comp=e.get('OCI_COMPARTMENT') or root
    if not any(r.is_home_region and r.region_name==cfg['region'] for r in ident.list_region_subscriptions(root).data): raise RuntimeError('Not home region')
    def all_(fn,*a,**kw): return oci.pagination.list_call_get_all_results(fn,*a,**kw).data
    name='project-server'; tag='github-always-free-launcher-v1'
    instances=all_(c.list_instances,comp)
    for i in instances:
        if i.freeform_tags.get('launcher')==tag and i.lifecycle_state not in ('TERMINATED','TERMINATING'):
            print('Existing managed instance: '+i.lifecycle_state)
            if i.lifecycle_state=='RUNNING': return 'done'
            if i.lifecycle_state in ('STOPPED','STOPPING'): raise RuntimeError('Existing instance stopped; inspect console')
            return 'pending'
    # Conservative guard: require no existing live A1 or boot/block volumes across accessible compartments.
    compartments=[root]+[x.id for x in all_(ident.list_compartments,root,compartment_id_in_subtree=True,access_level='ANY',lifecycle_state='ACTIVE')]
    ads=[a.name for a in ident.list_availability_domains(root).data]
    for cid in set(compartments+[comp]):
        if any(i.shape=='VM.Standard.A1.Flex' and i.lifecycle_state!='TERMINATED' for i in all_(c.list_instances,cid)): raise RuntimeError('Existing A1 usage; inspect free allowance')
        if any(v.lifecycle_state!='TERMINATED' for v in all_(b.list_volumes,cid)): raise RuntimeError('Existing block volume; 200 GB request unsafe')
        for ad in ads:
            if any(v.lifecycle_state!='TERMINATED' for v in all_(b.list_boot_volumes,ad,cid)): raise RuntimeError('Existing boot volume; 200 GB request unsafe')
    subnet=n.get_subnet(e['OCI_SUBNET']).data
    if subnet.prohibit_public_ip_on_vnic: raise RuntimeError('Public subnet required')
    if subnet.availability_domain: ads=[ad for ad in ads if ad==subnet.availability_domain]
    shape='VM.Standard.A1.Flex'; images=all_(c.list_images,comp,shape=shape,operating_system='Canonical Ubuntu',operating_system_version='24.04',lifecycle_state='AVAILABLE')
    images=[i for i in images if re.match(r'^Canonical-Ubuntu-24\.04-aarch64-',i.display_name)]
    if not images: raise RuntimeError('No matching standard Ubuntu ARM image')
    image=max(images,key=lambda i:i.time_created)
    key=e['SSH_PUBLIC_KEY'].strip()
    if not key.startswith(('ssh-ed25519 ','ssh-rsa ')): raise RuntimeError('Invalid SSH public key')
    if e.get('DRY_RUN')=='true': print('Validation passed; no launch submitted'); return 'validated'
    if e.get('CONFIRM_FREE_LIMITS')!='YES': raise RuntimeError('Confirm free limits first')
    m=oci.core.models
    for ad in ads:
        details=m.LaunchInstanceDetails(compartment_id=comp,availability_domain=ad,display_name=name,shape=shape,shape_config=m.LaunchInstanceShapeConfigDetails(ocpus=2,memory_in_gbs=12),source_details=m.InstanceSourceViaImageDetails(image_id=image.id,boot_volume_size_in_gbs=200,boot_volume_vpus_per_gb=10),create_vnic_details=m.CreateVnicDetails(subnet_id=subnet.id,assign_public_ip=True),metadata={'ssh_authorized_keys':key},freeform_tags={'launcher':tag})
        # Reuse token within UTC day for ambiguous responses; stop workflow on unexpected errors.
        from datetime import datetime, timezone
        token=str(uuid.uuid5(uuid.NAMESPACE_URL,root+ad+tag+datetime.now(timezone.utc).date().isoformat()))
        try:
            c.launch_instance(details,opc_retry_token=token,retry_strategy=oci.retry.NoneRetryStrategy())
            print('Launch accepted; next run checks instance state'); return 'pending'
        except oci.exceptions.ServiceError as exc:
            if exc.status==429: print('Rate limited; retry next schedule'); return 'retry'
            if 'out of host capacity' in exc.message.lower() or 'out of capacity' in exc.message.lower(): print('No capacity; retry next schedule'); continue
            raise
    return 'retry'

if __name__=='__main__':
    try: result=main()
    except Exception as exc:
        # Public logs: omit raw exception data and account identifiers.
        print('Stopped: '+type(exc).__name__+((' HTTP '+str(exc.status)+' '+str(exc.code)) if isinstance(exc,oci.exceptions.ServiceError) else (' '+str(exc) if isinstance(exc,RuntimeError) else '')))
        result='fatal'
    with open(os.environ['GITHUB_OUTPUT'],'a') as f: f.write('result='+result+'\n')
