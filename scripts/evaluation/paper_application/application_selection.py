"""Validate explicit retained canonical build selections; no legacy proof gates."""
import os
from pathlib import Path
from application_protocol import check, item, read, require

IMAGE = '4b80967f7868b1fefbe7fb375db95b1360f8df54039a9e2c26976a2d49a71cd8'
ACCEPTED = dict(adv='146c6424454f9009b2c9a89586437ff056d2aec1', rw='8eaa416564aa49c6ca57ba4e00733650db1e370d')


def verify(selected, system, full=True):
    check(selected['receipt'])
    config = read(selected['receipt']['path'])
    require(config['kind'] == 'application_retained_canonical_build' and config['system'] == system,
            'Require explicit retained canonical cold input configuration')
    require(config['retained_build_reused'] is True and config['new_build_claim'] is False and config['original_native_status'] == 'built',
            'Cold build reuse scope differs')
    require(config['image_id'] == IMAGE and config['canonical_source_path'] == '/work/source', 'Original compiler image/source context differs')
    variant = 'rw' if system == 'corten-rw' else 'adv'
    require(config['accepted_source_commit'] == ACCEPTED[variant], 'Actual accepted source version differs')
    for key in ('source_direct_byte_mode_link_comparison', 'common_payload_direct_byte_comparison',
                'iso_payload_direct_byte_comparison', 'iso_kernel_direct_byte_comparison',
                'sdk_common_direct_byte_comparison', 'products_equal_actual_native_build_outputs',
                'original_native_build_driver_direct_byte_comparison'):
        require(config[key] is True, 'Missing required actual source/input/product comparison: ' + key)
    feature = 'single_vmar_alloc' if system == 'corten-base' else ''
    benchmark = 'artifact_busy_poll,lazy_tlb_flush_on_unmap' if system in ('corten-adv', 'corten-rw') else 'artifact_busy_poll'
    expected = ['make', '-C', '/work/source', 'kernel_benchmark', 'RELEASE_LTO=1', 'FEATURES=' + feature,
                'BENCH_FEATURES=' + benchmark, 'SMP=1', 'MEM=64G', 'ARTIFACT_INITRAMFS=/work/input/initramfs.cpio.gz']
    require(config['commands'] == [['make', '-C', '/work/source', '/work/source/target/osdk-tool/bin/cargo-osdk'], expected], 'Actual original fixed build commands differ')
    require(config['original_command_exit_codes'] == [0, 0], 'Original native build failed')
    require(selected['products'] == config['selected_products'] and selected['payload'] == config['payload'], 'Selected retained inputs differ from actual qualified copies')
    for bound in [selected['receipt'], selected['payload'], *selected['products'].values()]:
        check(bound)
        require(os.statvfs(bound['path']).f_flag & os.ST_RDONLY, 'Retained input is writable inside runtime')
    if full:
        check(config['accepted_source_archive'])
    return config
