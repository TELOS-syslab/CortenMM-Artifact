"""Generate artifact evaluation plots independently of the paper."""
import plot_intro_two_micro
import plot_macro_notc
import plot_macro_single
import plot_macro_tc
import plot_micro_scale
import plot_micro_single
import plot_parsec_multi

def main():
    for module in (plot_intro_two_micro, plot_macro_notc, plot_macro_single,
                   plot_macro_tc, plot_micro_scale, plot_micro_single, plot_parsec_multi):
        module.main()

if __name__ == '__main__':
    main()
